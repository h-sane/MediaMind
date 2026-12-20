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

import sys
import threading
import time
from pathlib import Path

from mediamind.core.concurrency import TIMED_OUT, run_with_timeout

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


def _lock_for(key: str) -> threading.Lock:
    with _locks_guard:
        lock = _locks.setdefault(key, threading.Lock())
    return lock


def is_root_reachable(root: Path) -> bool:
    """True if `root` is a directory, probed with a bounded timeout and
    cached so a chronically offline root is only ever actually stat-ed once
    per `_CACHE_TTL_SECONDS` — and only by one caller at a time, so concurrent
    callers racing on the same cold root don't each leak their own probe
    thread."""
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

        def _probe() -> bool:
            try:
                return root.is_dir()
            except OSError:
                return False

        started = time.monotonic()
        outcome = run_with_timeout(_probe, _PROBE_TIMEOUT_SECONDS, limiter=_probe_limiter)
        if outcome is TIMED_OUT and time.monotonic() - started < _PROBE_TIMEOUT_SECONDS / 2:
            # Refused at once: every probe slot is held by a slow probe, so nothing was asked.
            # A busy drive is not a closed one (2026-12-05: a face scan kept an open vault busy
            # and 150 of its folders were called offline); keep the last answer, cache nothing.
            last = _cache.get(key)
            return last[1] if last is not None else False
        reachable = False if outcome is TIMED_OUT else bool(outcome)
        _cache[key] = (time.monotonic(), reachable)
        return reachable


_REFRESH_SECONDS = 3.0
_refreshing: set[str] = set()
_slow: set[str] = set()  # timed out once just now


def reachable_now(root: Path) -> bool:
    """`is_root_reachable` for a page that asks every few seconds and must see a drive come back
    at once: the last answer, never waited for, while one older than _REFRESH_SECONDS is asked
    again in the background for the next question. Only the first question ever waits."""
    key = str(root)
    cached = _cache.get(key)
    if cached is None:
        return is_root_reachable(root)
    if time.monotonic() - cached[0] >= _REFRESH_SECONDS:
        with _locks_guard:
            start = key not in _refreshing
            _refreshing.add(key)
        if start:
            threading.Thread(target=_refresh, args=(root,), name="reachability", daemon=True).start()
    return cached[1]


def _refresh(root: Path) -> None:
    key = str(root)

    def _probe() -> bool:
        try:
            return root.is_dir()
        except OSError:
            return False

    try:
        started = time.monotonic()
        outcome = run_with_timeout(_probe, _PROBE_TIMEOUT_SECONDS, limiter=_probe_limiter)
        if outcome is TIMED_OUT and time.monotonic() - started < _PROBE_TIMEOUT_SECONDS / 2:
            return  # every probe slot is busy: nothing was asked (see is_root_reachable)
        # One slow answer is a busy drive (a vault serving a scan); away is two in a row.
        if outcome is TIMED_OUT and key not in _slow and _cache.get(key, (0, False))[1]:
            _slow.add(key)
            _cache[key] = (time.monotonic(), True)
            return
        _slow.discard(key)
        _cache[key] = (time.monotonic(), False if outcome is TIMED_OUT else bool(outcome))
    finally:
        with _locks_guard:
            _refreshing.discard(key)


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
    _cache[str(root)] = (time.monotonic(), True)
