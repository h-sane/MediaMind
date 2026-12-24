"""Cached, bounded reachability probe for library roots.

Stat-ing an offline network share or a locked encrypted-drive vault
(Cryptomator/WinFsp) can block for the OS network timeout (tens of seconds)
instead of failing fast, and on Windows repeated attempts against a dead UNC
path can back up the shared SMB redirector, stalling I/O to *unrelated*
reachable drives too. Anything that touches many registered library roots in
a loop (watcher scheduling/polling, cross-library People aggregation) must
probe each root at most once per cache window, not once per call.
"""

from __future__ import annotations

import logging
import sys
import threading
import time
from pathlib import Path

from mediamind.core.concurrency import TIMED_OUT, run_with_timeout

logger = logging.getLogger(__name__)

_PROBE_TIMEOUT_SECONDS = 5.0
_CACHE_TTL_SECONDS = 60.0

# A timed-out probe leaks its background thread (concurrency.run_with_timeout
# can't kill it) sitting in the real OS call until the actual network/mount
# timeout fires — often far longer than _PROBE_TIMEOUT_SECONDS. Without a cap,
# a cold-cache sweep across dozens of offline roots leaks dozens of threads
# each holding a pending connection to a dead host, which backs up Windows'
# shared SMB redirector and stalls unrelated I/O (even to a local drive).
# Capping concurrent in-flight probes bounds that pileup process-wide.
_MAX_CONCURRENT_PROBES = 4
_probe_limiter = threading.Semaphore(_MAX_CONCURRENT_PROBES)

_cache: dict[str, tuple[float, bool]] = {}
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


# What each root last said itself. No answer in time is not in here: a vault serving a scan can take
# half a minute over one question, and that is a busy drive, not one that is away.
_answers: dict[str, bool] = {}
_told_slow: set[str] = set()


def _lock_for(key: str) -> threading.Lock:
    with _locks_guard:
        lock = _locks.setdefault(key, threading.Lock())
    return lock


def _answered(key: str, up: bool, why: str = "") -> None:
    before = _answers.get(key)
    _answers[key] = up
    _cache[key] = (time.monotonic(), up)
    slow = key in _told_slow
    _told_slow.discard(key)
    if up and (before is False or slow):
        logger.info("Folder answers again: %s", key)
    elif not up and before is not False:
        logger.info("Folder is not there (%s): %s", why, key)


def _probe(root: Path) -> bool:
    """Ask the drive. The answer is kept whenever it comes, also after the caller stopped waiting."""
    try:
        up, why = root.is_dir(), "not found"
    except OSError as exc:
        up, why = False, f"{type(exc).__name__} {getattr(exc, 'winerror', None) or exc.errno}"
    _answered(str(root), up, why)
    return up


def is_root_reachable(root: Path) -> bool:
    """True if `root` is a directory that answers now, probed with a bounded timeout and
    cached so a chronically offline root is only ever actually stat-ed once
    per `_CACHE_TTL_SECONDS` — and only by one caller at a time, so concurrent
    callers racing on the same cold root don't each leak their own probe
    thread. False also for a drive too busy to answer in time: for work that must not hang on it.
    To tell the user a drive is away, ask `reachable_now`."""
    key = str(root)

    def _cached() -> bool | None:
        cached = _cache.get(key)
        if cached is not None and time.monotonic() - cached[0] < _CACHE_TTL_SECONDS:
            return cached[1]
        return None

    hit = _cached()
    if hit is not None:
        return hit

    with _lock_for(key):
        hit = _cached()  # a racing caller may have just finished probing this key
        if hit is not None:
            return hit

        before = _cache.get(key)
        started = time.monotonic()
        outcome = run_with_timeout(lambda: _probe(root), _PROBE_TIMEOUT_SECONDS, limiter=_probe_limiter)
        if outcome is not TIMED_OUT:
            return bool(outcome)
        if time.monotonic() - started < _PROBE_TIMEOUT_SECONDS / 2:
            # Refused at once: every probe slot is held by a slow probe, so nothing was asked.
            # A busy drive is not a closed one (2026-12-05: a face scan kept an open vault busy
            # and 150 of its folders were called offline); keep the last answer, cache nothing.
            return before[1] if before is not None else False
        if _cache.get(key) is not before:  # it answered just now
            return _cache[key][1]
        _cache[key] = (time.monotonic(), False)
        if key not in _told_slow:
            _told_slow.add(key)
            logger.info("Folder gave no answer in %.0f s, its drive is busy: %s", _PROBE_TIMEOUT_SECONDS, key)
        return False


_REFRESH_SECONDS = 3.0
_refreshing: set[str] = set()


def reachable_now(root: Path) -> bool:
    """Whether to show `root` as connected, for a page that asks every few seconds and must see a
    drive come back at once: False only when the drive itself said it is not there, never because
    it was slow to answer. An answer older than _REFRESH_SECONDS is asked again in the background
    for the next question; only the first question ever waits."""
    key = str(root)
    cached = _cache.get(key)
    if cached is None:
        is_root_reachable(root)
    elif time.monotonic() - cached[0] >= _REFRESH_SECONDS:
        with _locks_guard:
            start = key not in _refreshing
            _refreshing.add(key)
        if start:
            threading.Thread(target=_refresh, args=(root,), name="reachability", daemon=True).start()
    return _answers.get(key, True)


def _refresh(root: Path) -> None:
    """Waits for as long as the drive takes, one question a root at a time."""
    try:
        if _probe_limiter.acquire(blocking=False):  # else every slot is busy: the next question asks
            try:
                _probe(root)
            finally:
                _probe_limiter.release()
    finally:
        with _locks_guard:
            _refreshing.discard(str(root))


def resolve_or_keep(path: Path) -> Path:
    """`path.resolve()`, or `path` made absolute when its drive won't answer: a locked vault raises
    WinError 1326, which `resolve()` lets through, and a list must not fail over one such path."""
    try:
        return path.resolve()
    except OSError:
        return path.absolute()


def same_drive_name(path: Path) -> Path:
    """`path` named the one way folders are compared, without a trip to a network drive: a mapped
    letter becomes its share, a share stays as it is, and only a local path is resolved. Resolving
    every person's folder through a vault took 47 s, with the rest of Who's who waiting behind it."""
    from mediamind.core.volumes import _mapped_share

    text = str(path)
    if text.startswith("\\\\"):
        return path
    if sys.platform == "win32" and len(path.drive) == 2 and (share := _mapped_share(path.drive)):
        return Path(share).joinpath(*path.parts[1:])
    return resolve_or_keep(path)


def mark_reachable(root: Path) -> None:
    """Record that `root` was just read successfully. A probe that timed out while the drive
    was busy (a vault serving another scan) is otherwise cached as offline for a minute, and a
    folder the scanner has just listed was refused as offline (2026-09-28)."""
    _answered(str(root), True)
