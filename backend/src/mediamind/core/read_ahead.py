"""Pictures read before their turn. Opening a file on a vault or network drive takes about a second
whatever its size, and those waits overlap (core/drives.picture_readers), while the face models take
a few files at a time: read by the same few threads, the models stood still behind the drive."""

from __future__ import annotations

import threading
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Iterable

from mediamind.core.concurrency import TIMED_OUT, hash_timeout_for, run_with_timeout
from mediamind.core.loaders import read_whole
from mediamind.core.scanner import KIND_IMAGE, ScannedFile

MAX_BYTES = 16 * 1024 * 1024  # a larger picture is read in its turn, so what waits in memory stays small
READ_SECONDS = 30.0  # past that the picture is read again in its turn, under the scan's own limit


class ReadAhead:
    """The bytes of `files`' pictures, in the order they will be asked for. `fill` belongs to one
    thread; `take` may be called from any."""

    def __init__(self, files: Iterable[ScannedFile], readers: int, limiter: threading.Semaphore | None = None) -> None:
        self._files = iter([f for f in files if f.kind == KIND_IMAGE and f.size <= MAX_BYTES])
        self._readers, self._limiter = readers, limiter
        self._pool = ThreadPoolExecutor(readers, thread_name_prefix="read-ahead")
        self._reads: dict[Path, Future] = {}

    def fill(self) -> None:
        while len(self._reads) < 2 * self._readers and (file := next(self._files, None)) is not None:
            self._reads[file.path] = self._pool.submit(
                run_with_timeout, lambda p=file.path: read_whole(p), hash_timeout_for(file.size, READ_SECONDS), self._limiter)

    def take(self, file: ScannedFile) -> bytes | None:
        """None when it was not read ahead or could not be: the caller then reads the file itself."""
        future = self._reads.pop(file.path, None)
        if future is None:
            return None
        try:
            data = future.result()
        except Exception:
            return None
        return None if data is TIMED_OUT else data

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._reads.clear()
