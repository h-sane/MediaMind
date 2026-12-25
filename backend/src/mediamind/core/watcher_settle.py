"""Settled-file detection and catch-up listing for the library watcher (WATCHDOG_PLAN D2.1, D7).

`SettleTracker` holds changed paths until each file is finished: its size and modified time have
been unchanged for `settle_seconds`, no program has it open for writing, and the file is whole by
its own format (video_file.unfinished). No one of these is enough: a paused download is steady, a
preallocated one has its final size from the start, and a new one is often empty for a while. `catch_up_delta` lists a watched folder once and returns the
media that the library's index does not know, or knows with another size/mtime — the files that
arrived while the app was closed or the drive was away.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import Callable

from mediamind.core import folder_choices
from mediamind.core.downloading import DAMAGED_VIDEO_SECONDS, damaged_after
from mediamind.core.scanner import kind_of, scan_folder
from mediamind.core.shared_open import held_for_writing, open_shared
from mediamind.core.video_file import unfinished
from mediamind.store.db import LibraryOffline, open_library_db

logger = logging.getLogger("mediamind.watcher")

SETTLE_SECONDS = 2.0
_SHOWN_AFTER_SECONDS = 3.0  # a file waiting longer than this is listed as still downloading
_COMING_SECONDS = 120.0  # and no longer than this after its last change, unless a program has it open
_NOT_LOOKED = object()
_UNREADABLE_RETRY_SECONDS = 600.0  # a damaged file on a drive that answers: asked again this seldom
_STALLED_WARN_SECONDS = 600.0  # a stalled download keeps waiting; it is logged once after this
_MTIME_TOLERANCE_SECONDS = 1.0  # FAT stores 2 s resolution; sub-second drift is not a change


def _folder_answers(path: str) -> bool:
    try:
        os.stat(os.path.dirname(path))
        return True
    except OSError:
        return False


def _opens(path: str) -> bool:
    try:
        with open_shared(path) as f:
            f.read(1)
        return True
    except OSError:
        return False


class SettleTracker:
    def __init__(self, settle_seconds: float = SETTLE_SECONDS, clock: Callable[[], float] = time.monotonic) -> None:
        self._settle = settle_seconds
        self._clock = clock
        self._lock = threading.Lock()
        # lib_id -> path -> [last (size, mtime), time it was first seen so, time first held, warned,
        #                    why it is not whole (None: it is), listed as still downloading]
        self._held: dict[str, dict[str, list]] = {}
        self._away: set[str] = set()  # libraries whose drive didn't answer on the last pass
        self._unreadable: dict[str, float] = {}  # path -> when to ask again
        self._newly_arriving: list[str] = []

    def hold(self, lib_id: str, paths: list[str]) -> None:
        now = self._clock()
        with self._lock:
            held = self._held.setdefault(lib_id, {})
            for p in paths:
                held.setdefault(p, [None, now, now, False, _NOT_LOOKED, False])

    def arriving(self) -> list[tuple[str, str, int]]:
        """(library, path, size so far) of the files still being downloaded or copied."""
        with self._lock:
            return [(lib_id, p, entry[0][0]) for lib_id, held in self._held.items() for p, entry in held.items() if entry[5]]

    def take_newly_arriving(self) -> list[str]:
        """Files found to be still downloading since the last call."""
        with self._lock:
            out, self._newly_arriving = self._newly_arriving, []
        return out

    def changing(self, within: float) -> bool:
        """Whether any held file is new or changed in the last `within` seconds: something is
        still arriving."""
        now = self._clock()
        with self._lock:
            return any(now - e[1] < within for held in self._held.values() for e in held.values())

    def held(self) -> list[str]:
        """Files on their way in; not the damaged ones, nor those of a drive that is away: they
        could wait for days."""
        with self._lock:
            return [path for lib_id, held in self._held.items() if lib_id not in self._away
                    for path in held if path not in self._unreadable]

    def drop(self, lib_id: str) -> None:
        with self._lock:
            self._held.pop(lib_id, None)

    def release(self) -> dict[str, list[str]]:
        """Paths that have settled since the last call, per library; the rest stay held.
        A stat per path per call; the open only once the size has been steady long enough."""
        now = self._clock()
        # The stats and opens run outside the lock (a network share can take seconds each), so
        # event threads calling hold() never wait on them. Only this method changes an entry.
        with self._lock:
            items = [(lib_id, path, entry) for lib_id, held in self._held.items() for path, entry in held.items()]
        done: list[tuple[str, str, list, bool]] = []  # (lib, path, entry, settled)
        away: set[str] = set()
        for lib_id, path, entry in items:
            if lib_id in away or now < self._unreadable.get(path, now):
                continue
            try:
                st = os.stat(path)
            except (FileNotFoundError, NotADirectoryError):
                done.append((lib_id, path, entry, False))  # moved or deleted while waiting
                with self._lock:
                    self._unreadable.pop(path, None)
                continue
            except OSError as exc:
                # One damaged file (Windows error 1117) must not hold up the rest of its folder:
                # one alone kept every other file unread, at every start.
                if _folder_answers(path):
                    if path not in self._unreadable:
                        logger.warning("watcher: %s can't be read (%s) though its folder can; the other files go on",
                                       Path(path).name, exc.strerror or exc)
                    with self._lock:
                        self._unreadable[path] = now + _UNREADABLE_RETRY_SECONDS
                    continue
                # Drive busy or away (a locked vault): its other files would each wait out the
                # same network timeout, and every other folder's arrivals behind them. They all
                # stay held and are tried again on the next pass.
                away.add(lib_id)
                continue
            if path in self._unreadable:
                with self._lock:
                    del self._unreadable[path]
            stamp = (st.st_size, st.st_mtime_ns)
            grew = entry[0] is not None and stamp != entry[0]
            if stamp != entry[0]:
                entry[0], entry[1], entry[4] = stamp, now, _NOT_LOOKED
            steady = now - entry[1]
            # Looked at once per (size, mtime), not once per pass, and only once it opens: what
            # cannot be read yet must not be remembered as whole.
            writing = steady >= self._settle and held_for_writing(path)
            readable = steady >= self._settle and not writing and _opens(path)
            if readable and entry[4] is _NOT_LOOKED:
                entry[4] = unfinished(path)
            limit = damaged_after(kind_of(Path(path)))
            damaged = entry[4] != "empty" and steady >= limit
            if readable and (entry[4] is None or damaged):
                done.append((lib_id, path, entry, True))
                continue
            # One that stopped half way waits here too, but nothing is downloading it.
            if writing or grew or (readable and abs(time.time() - st.st_mtime) < _COMING_SECONDS):
                if not entry[5] and now - entry[2] >= _SHOWN_AFTER_SECONDS:
                    with self._lock:
                        entry[5] = True
                        self._newly_arriving.append(path)
            elif steady >= self._settle:
                entry[5] = False
            if not entry[3] and now - entry[2] >= _STALLED_WARN_SECONDS:
                entry[3] = True
                logger.warning("watcher: %s is still not ready to read after %d s; still waiting",
                               Path(path).name, _STALLED_WARN_SECONDS)
        for lib_id in away - self._away:
            logger.warning("watcher: %d files wait for their drive to answer", len(self._held.get(lib_id, {})))
        for lib_id in self._away - away:
            logger.info("watcher: the drive answers again; its waiting files go on")
        self._away = away
        ready: dict[str, list[str]] = {}
        with self._lock:
            for lib_id, path, entry, settled in done:
                held = self._held.get(lib_id)
                if held is None or held.get(path) is not entry:
                    continue  # its library stopped being watched meanwhile
                del held[path]
                if settled:
                    ready.setdefault(lib_id, []).append(path)
                if not held:
                    del self._held[lib_id]
        return ready


def catch_up_delta(root: Path) -> list[str] | None:
    """Media under `root` that its index lacks or holds with another size/mtime. An index with
    no files at all (never scanned) yields [] — turning a watch on must not face-scan a whole
    folder's history. None when the root or its index is unreachable (try again later)."""
    try:
        conn = open_library_db(root)
        try:
            indexed = {r["path"]: (r["size"], r["mtime"]) for r in conn.execute("SELECT path, size, mtime FROM files")}
            half = {r["path"] for r in conn.execute("SELECT path FROM unprocessed_files WHERE reason IN ('incomplete', 'empty')")}
        finally:
            conn.close()
        if not indexed:
            logger.info("watcher: %s has never been scanned; watching from now on, no catch-up", root)
            return []
        delta = []
        skipped = folder_choices.unwatched_test(root)
        for f in scan_folder(root):
            if not f.is_media or skipped(f.path):
                continue
            try:
                rel = f.path.relative_to(root).as_posix()  # the same key ingest stores
            except ValueError:
                continue
            known = indexed.get(rel)
            # Indexed while it was still downloading, and not grown since: it still waits for the rest.
            waits = (not f.size or rel in half) and time.time() - f.mtime < DAMAGED_VIDEO_SECONDS
            if known is None or waits or known[0] != f.size or abs(known[1] - f.mtime) > _MTIME_TOLERANCE_SECONDS:
                delta.append(str(f.path))
        return delta
    except (LibraryOffline, OSError):
        return None
