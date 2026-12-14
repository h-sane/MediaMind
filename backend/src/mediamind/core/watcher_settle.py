"""Settled-file detection and catch-up listing for the library watcher (WATCHDOG_PLAN D2.1, D7).

`SettleTracker` holds changed paths until each is safe to read: its size has been unchanged for
`settle_seconds`, it opens for reading (a download or copy still being written grows, or is
locked by the writer on Windows) and, for an MP4, all the bytes it declares are there (a download
that pauses looks settled but is not). `catch_up_delta` lists a watched folder once and returns the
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

from mediamind.core.scanner import scan_folder
from mediamind.core.shared_open import open_shared
from mediamind.core.video_file import is_truncated
from mediamind.store.db import LibraryOffline, open_library_db

logger = logging.getLogger("mediamind.watcher")

SETTLE_SECONDS = 2.0
# A video that has not grown for this long and is still cut off is damaged, not downloading: it is
# read as it is, so that no file is left out.
_INCOMPLETE_WAIT_SECONDS = 600.0
_STALLED_WARN_SECONDS = 600.0  # a stalled download keeps waiting; it is logged once after this
_MTIME_TOLERANCE_SECONDS = 1.0  # FAT stores 2 s resolution; sub-second drift is not a change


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
        # lib_id -> path -> [last size, time that size was first seen, time first held, warned,
        #                    cut off at that size (None: not looked yet)]
        self._held: dict[str, dict[str, list]] = {}
        self._away: set[str] = set()  # libraries whose drive didn't answer on the last pass

    def hold(self, lib_id: str, paths: list[str]) -> None:
        now = self._clock()
        with self._lock:
            held = self._held.setdefault(lib_id, {})
            for p in paths:
                held.setdefault(p, [None, now, now, False, None])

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
            if lib_id in away:
                continue
            try:
                size = os.stat(path).st_size
            except (FileNotFoundError, NotADirectoryError):
                done.append((lib_id, path, entry, False))  # moved or deleted while waiting
                continue
            except OSError:
                # Drive busy or away (a locked vault): its other files would each wait out the
                # same network timeout, and every other folder's arrivals behind them. They all
                # stay held and are tried again on the next pass.
                away.add(lib_id)
                continue
            if size != entry[0]:
                entry[0], entry[1], entry[4] = size, now, None
            steady = now - entry[1]
            quiet = size is not None and steady >= self._settle
            # Read once per size, not once per pass: a file cannot become whole without growing.
            # It opens first: what cannot be read yet must not be remembered as whole.
            readable = quiet and _opens(path)
            if readable and entry[4] is None:
                entry[4] = is_truncated(path)
            if readable and (steady >= _INCOMPLETE_WAIT_SECONDS or not entry[4]):
                done.append((lib_id, path, entry, True))
            elif not entry[3] and now - entry[2] >= _STALLED_WARN_SECONDS:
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
        finally:
            conn.close()
        if not indexed:
            logger.info("watcher: %s has never been scanned; watching from now on, no catch-up", root)
            return []
        delta = []
        for f in scan_folder(root):
            if not f.is_media:
                continue
            try:
                rel = f.path.relative_to(root).as_posix()  # the same key ingest stores
            except ValueError:
                continue
            known = indexed.get(rel)
            if known is None or known[0] != f.size or abs(known[1] - f.mtime) > _MTIME_TOLERANCE_SECONDS:
                delta.append(str(f.path))
        return delta
    except (LibraryOffline, OSError):
        return None
