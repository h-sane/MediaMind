"""The same video in another folder, from the fingerprints every folder's videos have
(core/video_signature.py): saved twice, re-encoded, resized, or a longer version of it.

`find` compares some videos with all the others. Only what a fingerprint lacks is read from a
file, once: the frame table of two videos that may be the same file saved twice, and a few frames
of a longer video whose start looks like a shorter one. A video whose drive is away is matched by
what is known already.

`Filler` takes the fingerprints that are missing (videos scanned for faces only never got one), in
the background after start, a slice a job, so a scan the user starts never waits long behind it.
"""

from __future__ import annotations

import bisect
import json
import logging
import os
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

import numpy as np

from mediamind.core import dedupe, foreground, video_signature
from mediamind.core.concurrency import TIMED_OUT, run_with_timeout
from mediamind.core.drives import drive_key
from mediamind.core.reachability import is_root_reachable
from mediamind.store import video_prints
from mediamind.store.db import LibraryOffline, library_index_exists, open_library_db
from mediamind.store.duplicates import cached_tails, cached_video_signature, store_tails
from mediamind.store.fingerprints import SKIP, Arrival, Copy
from mediamind.store.video_prints import VideoPrint

logger = logging.getLogger(__name__)

READ_SECONDS = 30.0
READ_BUDGET_SECONDS = 60.0  # what one comparison may read of slow drives; the rest is read by the next one


def _candidates(mine: list[VideoPrint], others: list[VideoPrint]):
    """(one of mine, one of the others, "lookalike" | "longer" still to be confirmed)."""
    if not mine or not others:
        return
    others = sorted(others, key=lambda p: p.signature.duration)
    durations = [p.signature.duration for p in others]
    frames = np.array([[h or 0 for h in p.signature.frames] for p in others], dtype=np.uint64)
    read = np.array([[h is not None for h in p.signature.frames] for p in others])
    for m in mine:
        d = m.signature.duration
        # The same allowance as durations_close, seen from the shorter and from the longer side.
        low, high = min(d - 0.5, d * 0.97), max(d + 0.5, d / 0.97)
        a, b = bisect.bisect_left(durations, low), bisect.bisect_right(durations, high)
        # Thousands of videos share a length: a first pass over all of them at once, with the wider
        # of same_video's two limits, and same_video itself for the few that are left.
        apart = np.bitwise_count(frames[a:b] ^ np.array([h or 0 for h in m.signature.frames], dtype=np.uint64))
        both = read[a:b] & np.array([h is not None for h in m.signature.frames])
        widest = max(video_signature.MAX_FRAME_DISTANCE, video_signature.SINGLE_FRAME_DISTANCE)
        for i in np.nonzero(both.any(axis=1) & ~(both & (apart > widest)).any(axis=1))[0]:
            o = others[a + int(i)]
            if video_signature.same_video(m.signature, o.signature):
                yield m, o, "lookalike"
    starts = [p for p in others if p.signature.frames[0] is not None]
    if not starts:
        return
    bits = np.array([p.signature.frames[0] for p in starts], dtype=np.uint64)
    for m in mine:
        if m.signature.frames[0] is None:
            continue
        near = np.bitwise_count(bits ^ np.uint64(m.signature.frames[0])) <= video_signature.START_DISTANCE
        for i in np.nonzero(near)[0]:
            o = starts[int(i)]
            if video_signature.durations_close(m.signature.duration, o.signature.duration):
                continue
            short = m if m.signature.duration < o.signature.duration else o
            if any(h is not None for h in short.signature.frames[1:]):  # the first frame alone proves nothing
                yield m, o, "longer"


class _Reader:
    """What is still to be read from the files, read at most once and kept with the fingerprint."""

    def __init__(self, up) -> None:
        self._up = up  # whether a file can be read now
        self._streams: dict[str, video_signature.VideoSignature] = {}
        self._tails: dict[str, dict] = {}
        self._until = time.monotonic() + READ_BUDGET_SECONDS

    def _readable(self, p: VideoPrint) -> bool:
        return time.monotonic() < self._until and self._up(p)

    def _keep(self, p: VideoPrint, sig, tails: dict | None = None) -> dict:
        """Store `sig` (and more frames) for this video; returns all frames known of it."""
        with closing(open_library_db(Path(p.root))) as conn:
            known = cached_tails(conn, p.rel, p.size, p.mtime) | (tails or {})
            store_tails(conn, p.rel, p.size, p.mtime, video_signature.encode(sig or self._streams.get(p.path, p.signature)), known)
        self._tails[p.path] = known
        return known

    def stream(self, p: VideoPrint):
        if p.signature.stream is None and p.path not in self._streams:
            self._streams[p.path] = p.signature
            if self._readable(p):
                got = run_with_timeout(lambda: video_signature.with_stream(Path(p.path), p.signature), READ_SECONDS)
                if got is not TIMED_OUT:
                    self._streams[p.path] = got
                    self._keep(p, got)
        return self._streams.get(p.path, p.signature)

    def continues(self, short: VideoPrint, long: VideoPrint) -> bool:
        times = video_signature.continue_times(short.signature)
        known = self._tails.get(long.path) or json.loads(long.tails or "{}")
        unread = [t for t in times if f"{t:.3f}" not in known]
        if unread:
            if not self._readable(long):
                return False
            got = run_with_timeout(lambda: video_signature.hashes_at(Path(long.path), unread), READ_SECONDS)
            if got is TIMED_OUT:
                return False
            known = self._keep(long, None, {f"{t:.3f}": h for t, h in zip(unread, got)})
        return video_signature.continues(short.signature, [known[f"{t:.3f}"] for t in times])


def find(registry, library_id: str, is_mine, hashes: dict[str, str], exists, skip: set[frozenset] = frozenset(),
         size_of=lambda path: None, say=lambda text: None) -> list[Copy]:
    """Pairs of a video `is_mine(normcased path)` says yes to with one it says no to. `hashes`: normcased
    path -> content hash, for those that have one (a video no other file shares its size with never does).
    `exists` as in fingerprints.find_copies; `skip`: pairs (normcased paths) known already; `size_of(path)`:
    a file's size when it is known without asking its drive; `say(text)` hears how far it is. The
    kind is "same" (the same video data, an exact copy), "lookalike" or "longer"."""
    started = time.monotonic()
    prints = video_prints.load(registry.list())
    mine, others = [], []
    for p in prints:
        (mine if is_mine(p.key) else others).append(p)
    states: dict[str, object] = {}

    def there(p: VideoPrint):
        if p.path not in states:
            got = exists(p.path, p.library_id)
            states[p.path] = None if got == SKIP else got  # its fingerprint is in the index: away, not gone
        return states[p.path]

    reader = _Reader(lambda p: there(p) is True)
    out: list[Copy] = []
    todo = [c for c in _candidates(mine, others) if frozenset((c[0].key, c[1].key)) not in skip]
    for n, (m, o, kind) in enumerate(todo, 1):
        say(f"Looking for copies in your other folders: {n} of {len(todo)} videos")
        foreground.wait_for_pages(2.0)
        # A fingerprint outlives its file (moved away, say), on either side.
        if there(m) is False or there(o) is False:
            continue
        try:
            if there(o) is True:
                size = size_of(o.path)
                if (os.stat(o.path).st_size if size is None else size) != o.size:
                    continue  # another file has taken its place since
            if kind == "longer":
                short, long = (m, o) if m.signature.duration < o.signature.duration else (o, m)
                if not reader.continues(short, long):
                    continue
            elif video_signature.may_share_stream(m.signature, o.signature) \
                    and video_signature.same_stream(reader.stream(m), reader.stream(o)):
                kind = "same"
        except Exception:
            logger.warning("video copies: one pair could not be compared", exc_info=True)
            if kind == "longer":
                continue
        out.append(Copy(Arrival(m.path, hashes.get(m.key, ""), m.size, None, library_id), kind, o.path, o.library_id))
    if mine:
        logger.info("video copies: %d videos compared with %d in other folders in %.1f s, %d pairs",
                    len(mine), len(others), time.monotonic() - started, len(out))
    order = {"same": 0, "lookalike": 1, "longer": 2}
    return sorted(out, key=lambda c: order[c.kind])


SLICE_SECONDS = 60.0  # what one job may take of a drive, so a scan the user starts waits no longer
SLICE = 20  # videos in a folder's first job; the next ones are sized by how long it took
MAX_SLICE = 300
START_SECONDS = 120.0  # after the app's own start-up reads, which keep a vault busy
RETRY_SECONDS = 15 * 60
STALLS = 8  # videos that did not open in time: the drive is busy with something else
CALM_SECONDS = 3.0  # without another job before this one goes on
TELL_SECONDS = 10 * 60


class Filler:
    """Fingerprints the videos that have none, one at a time, while nothing else is going on. It
    stops for any other job (`busy`) and waits while a page waits for an answer (`asked`).
    `done()` now and then, when there are new ones to compare."""

    def __init__(self, registry, job_manager, done=lambda: None, busy=lambda: False, asked=lambda: False) -> None:
        self._registry, self._jm, self._done = registry, job_manager, done
        self._busy, self._asked = busy, asked
        self._stop = threading.Event()
        self._told = time.monotonic()

    def start(self) -> None:
        threading.Thread(target=self._run, name="video-fingerprints", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _missing(self, lib) -> list[tuple[str, int, float]]:
        if not library_index_exists(lib.root) or not is_root_reachable(Path(lib.root)):
            return []
        with closing(open_library_db(Path(lib.root))) as conn:
            return video_prints.videos_without(conn)

    def _run(self) -> None:
        wait = START_SECONDS
        while not self._stop.wait(wait) and self.round():
            wait = RETRY_SECONDS

    def _calm(self) -> bool:
        """Waits until no other job has run for a moment. False when the app closes."""
        since = None
        while True:
            if self._busy():
                since = None
            elif since is None:
                since = time.monotonic()
            if since is not None and time.monotonic() - since >= CALM_SECONDS:
                return not self._stop.is_set()
            if self._stop.wait(0.5):
                return False

    def _give_way(self) -> bool:
        """Between two videos: whether to stop here. A page being answered is only waited for."""
        until = time.monotonic() + 5.0
        while self._asked() and time.monotonic() < until and not self._stop.is_set():
            time.sleep(0.05)
        return self._stop.is_set() or self._busy()

    def round(self) -> bool:
        """Every folder once. True when a drive stopped answering and has videos left: it is left
        alone for a while, with all its folders, rather than asked harder."""
        tired: set[str] = set()
        new = False
        for lib in self._registry.list():
            if (drive := drive_key(Path(lib.root))) in tired:
                continue
            try:
                if not self._calm():
                    return False
                todo, size = self._missing(lib), SLICE
                while todo and drive not in tired and self._calm():
                    part, took = todo[:size], []

                    def read(ctx) -> dict:
                        started = time.monotonic()  # its turn has come: waiting for the drive is not reading
                        result, left = fingerprint(Path(lib.root), part, ctx, self._give_way)
                        took.append((time.monotonic() - started, result["videos"], left))
                        if result["slow"] >= min(STALLS, len(part)):
                            tired.add(drive)
                        return result

                    # No folder is named: the job reads videos and blocks no answer on any page.
                    self._jm.run_sync("", "video-fingerprints", read, triggered_by="watcher", where=Path(lib.root))
                    seconds, count, left = took[0] if took else (0.0, 0, [])
                    todo = left + todo[len(part):]
                    if count:
                        size = max(4, min(MAX_SLICE, int(count * SLICE_SECONDS / max(seconds, 0.1))))
                        new = True
                    if new and time.monotonic() - self._told >= TELL_SECONDS:
                        self._told, new = time.monotonic(), False
                        self._done()
            except (LibraryOffline, OSError, sqlite3.Error):
                logger.warning("video fingerprints: a folder could not be read; tried again at the next start", exc_info=True)
            except Exception:
                logger.exception("video fingerprints: stopped for one folder")
        if new:
            self._done()
        if tired:
            logger.info("video fingerprints: %d drives did not answer in time; tried again in %d minutes", len(tired), RETRY_SECONDS // 60)
        return bool(tired)


def fingerprint(root: Path, files: list[tuple[str, int, float]], ctx, give_way) -> tuple[dict, list[tuple[str, int, float]]]:
    """What became of these videos, and the ones not reached because something else came first."""
    reached = 0

    def progress(done: int, total: int) -> None:
        nonlocal reached
        reached = done
        ctx.report_progress(done, total, "reading videos", files[min(done, len(files) - 1)][0] if files else "")

    with closing(open_library_db(root)) as conn:
        # One reader, in the order given: the first `reached` are the ones looked at.
        got = dedupe.video_signatures(conn, root, files, progress, lambda: ctx.cancelled() or give_way(), workers=1)
        slow = sum(1 for rel, size, mtime in files[:reached]
                   if video_signature.slow_since(cached_video_signature(conn, rel, size, mtime) or "") is not None)
    return {"videos": reached, "fingerprinted": len(got), "slow": slow}, files[reached:]
