"""One notification for everything that arrived in the watched folders: how many files, how many
faces were found in them, how many are duplicates. It is due once nothing has arrived or been
scanned for QUIET_SECONDS. Kept in a file, so a restart in the middle loses nothing."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Callable

logger = logging.getLogger(__name__)

QUIET_SECONDS = 30 * 60.0


def quiet_seconds() -> float:
    return float(os.environ.get("MEDIAMIND_ARRIVAL_QUIET_SECONDS") or QUIET_SECONDS)


class ArrivalSummary:
    def __init__(self, path: Path, quiet: float | None = None, clock: Callable[[], float] = time.time) -> None:
        self._path = path
        self.quiet = quiet_seconds() if quiet is None else quiet
        self._clock = clock
        self._lock = threading.Lock()
        self._files: dict[str, int] = {}  # new file -> faces found in it
        self._copies: dict[str, list] = {}  # new file -> [the file it copies, that file's folder id]
        self._last = 0.0
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            self._files, self._copies, self._last = saved["files"], saved["copies"], saved["last"]
        except (OSError, ValueError, KeyError):
            pass

    def _save(self) -> None:
        try:
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"files": self._files, "copies": self._copies, "last": self._last}), encoding="utf-8")
            os.replace(tmp, self._path)
        except OSError:
            logger.exception("arrival summary: could not be saved")

    def add(self, files: dict[str, int], copies: dict[str, list]) -> None:
        with self._lock:
            self._files.update(files)
            self._copies.update(copies)
            self._last = self._clock()
            self._save()

    def touch(self) -> None:
        """Something is still arriving or being scanned: the quiet time starts again."""
        with self._lock:
            if self._files:
                self._last = self._clock()

    def due(self) -> bool:
        with self._lock:
            return bool(self._files) and self._clock() - self._last >= self.quiet

    def take(self, is_there: Callable[[str, str | None], bool]) -> dict:
        """The totals, and a clean slate. A copy whose other file was deleted since does not count."""
        with self._lock:
            files, copies = self._files, self._copies
            self._files, self._copies = {}, {}
            self._save()
        duplicates = sum(1 for other, lib in copies.values() if is_there(other, lib))
        return {"new": len(files), "faces": sum(files.values()), "duplicates": duplicates}


def run(summary: ArrivalSummary, stop: threading.Event, busy: Callable[[], bool], listening: Callable[[], bool],
        announce: Callable[[], None]) -> None:
    """The loop behind the notification (a daemon thread of the app's engine)."""
    every = min(15.0, max(0.5, summary.quiet / 4))
    while not stop.wait(every):
        try:
            if busy():
                summary.touch()
            elif summary.due() and listening():
                announce()
        except Exception:
            logger.exception("arrival summary: check failed")
