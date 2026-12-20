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
import logging
import os
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

import numpy as np

from mediamind.core import dedupe, video_signature
from mediamind.core.concurrency import TIMED_OUT, run_with_timeout
from mediamind.core.reachability import reachable_now
from mediamind.store import video_prints
from mediamind.store.db import LibraryOffline, library_index_exists, open_library_db
from mediamind.store.duplicates import cached_tails, store_tails
from mediamind.store.fingerprints import SKIP, Arrival, Copy
from mediamind.store.video_prints import VideoPrint

logger = logging.getLogger(__name__)

READ_SECONDS = 30.0


def _candidates(mine: list[VideoPrint], others: list[VideoPrint]):
    """(one of mine, one of the others, "lookalike" | "longer" still to be confirmed)."""
    others = sorted(others, key=lambda p: p.signature.duration)
    durations = [p.signature.duration for p in others]
    for m in mine:
        d = m.signature.duration
        # The same allowance as durations_close, seen from the shorter and from the longer side.
        low, high = min(d - 0.5, d * 0.97), max(d + 0.5, d / 0.97)
        for o in others[bisect.bisect_left(durations, low):bisect.bisect_right(durations, high)]:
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

    def _keep(self, p: VideoPrint, sig, tails: dict | None = None) -> dict:
        """Store `sig` (and more frames) for this video; returns all frames known of it."""
        with closing(open_library_db(Path(p.root))) as conn:
            known = cached_tails(conn, p.rel, p.size, p.mtime)
            if sig is not None or tails:
                known |= tails or {}
                store_tails(conn, p.rel, p.size, p.mtime, video_signature.encode(sig or self._streams.get(p.path, p.signature)), known)
            return known

    def stream(self, p: VideoPrint):
        if p.signature.stream is None and p.path not in self._streams:
            self._streams[p.path] = p.signature
            if self._up(p):
                got = run_with_timeout(lambda: video_signature.with_stream(Path(p.path), p.signature), READ_SECONDS)
                if got is not TIMED_OUT:
                    self._streams[p.path] = got
                    self._keep(p, got)
        return self._streams.get(p.path, p.signature)

    def continues(self, short: VideoPrint, long: VideoPrint) -> bool:
        times = video_signature.continue_times(short.signature)
        known = self._keep(long, None)
        unread = [t for t in times if f"{t:.3f}" not in known]
        if unread:
            if not self._up(long):
                return False
            got = run_with_timeout(lambda: video_signature.hashes_at(Path(long.path), unread), READ_SECONDS)
            if got is TIMED_OUT:
                return False
            known = self._keep(long, None, {f"{t:.3f}": h for t, h in zip(unread, got)})
        return video_signature.continues(short.signature, [known[f"{t:.3f}"] for t in times])


def find(registry, library_id: str, is_mine, hashes: dict[str, str], exists, skip: set[frozenset] = frozenset()) -> list[Copy]:
    """Pairs of a video `is_mine(path)` says yes to with one it says no to. `hashes`: normcased
    path -> content hash, for those that have one (a video no other file shares its size with never does).
    `exists` as in fingerprints.find_copies; `skip`: pairs (normcased paths) known already. The
    kind is "same" (the same video data, an exact copy), "lookalike" or "longer"."""
    started = time.monotonic()
    prints = video_prints.load(registry.list())
    mine = [p for p in prints if is_mine(p.path)]
    others = [p for p in prints if not is_mine(p.path)]
    states: dict[str, object] = {}

    def there(p: VideoPrint):
        if p.path not in states:
            got = exists(p.path, p.library_id)
            states[p.path] = None if got == SKIP else got  # its fingerprint is in the index: away, not gone
        return states[p.path]

    reader = _Reader(lambda p: there(p) is True)
    out: list[Copy] = []
    for m, o, kind in _candidates(mine, others):
        if frozenset((os.path.normcase(m.path), os.path.normcase(o.path))) in skip or there(o) is False:
            continue
        try:
            if there(o) is True and os.stat(o.path).st_size != o.size:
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
        out.append(Copy(Arrival(m.path, hashes.get(os.path.normcase(m.path), ""), m.size, None, library_id), kind, o.path, o.library_id))
    if mine:
        logger.info("video copies: %d videos compared with %d in other folders in %.1f s, %d pairs",
                    len(mine), len(others), time.monotonic() - started, len(out))
    order = {"same": 0, "lookalike": 1, "longer": 2}
    return sorted(out, key=lambda c: order[c.kind])


SLICE = 300  # videos a job: about a minute on an SSD


class Filler:
    """Fingerprints the videos that have none, one folder at a time, `done()` after each folder that got some."""

    def __init__(self, registry, job_manager, done=lambda: None) -> None:
        self._registry, self._jm, self._done = registry, job_manager, done
        self._stop = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._run, name="video-fingerprints", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _missing(self, lib) -> list[tuple[str, int, float]]:
        if not library_index_exists(lib.root) or not reachable_now(Path(lib.root)):
            return []
        with closing(open_library_db(Path(lib.root))) as conn:
            return video_prints.videos_without(conn)

    def _run(self) -> None:
        for lib in self._registry.list():
            if self._stop.is_set():
                return
            try:
                todo = self._missing(lib)
                for i in range(0, len(todo), SLICE):
                    if self._stop.is_set():
                        return
                    part = todo[i:i + SLICE]
                    # No folder is named: the job reads videos and blocks no answer on any page.
                    self._jm.run_sync("", "video-fingerprints", lambda ctx: fingerprint(Path(lib.root), part, ctx, self._stop),
                                      triggered_by="watcher", where=Path(lib.root))
                if todo:
                    self._done()
            except (LibraryOffline, OSError, sqlite3.Error):
                logger.warning("video fingerprints: a folder could not be read; tried again at the next start", exc_info=True)
            except Exception:
                logger.exception("video fingerprints: stopped for one folder")


def fingerprint(root: Path, files: list[tuple[str, int, float]], ctx, stop: threading.Event) -> dict:
    with closing(open_library_db(root)) as conn:
        got = dedupe.video_signatures(conn, root, files, lambda d, t: ctx.report_progress(d, t, "reading videos"),
                                      lambda: ctx.cancelled() or stop.is_set())
    return {"videos": len(files), "fingerprinted": len(got)}
