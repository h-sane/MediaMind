"""Makes a new, empty database file.

SQLite waits for the disk after every table it adds: 95 times for a folder's index, 183 for the
app-wide one, which took over 5 s on a slow disk (measured 2026-12-27). An empty file has nothing to
lose, so it is made aside without those waits, written to the disk once, and then put in place whole:
no other thread or process ever opens it half-built."""

from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Callable


def make_new(path: Path, set_up: Callable[[sqlite3.Connection], None]) -> None:
    """`path`, with what `set_up` puts in it. A file that is already there is never replaced."""
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    aside = path.with_name(f"{path.stem}.new-{os.getpid()}-{threading.get_ident()}{path.suffix}")
    leftovers = [aside, *(aside.with_name(aside.name + end) for end in ("-wal", "-shm", "-journal"))]
    for leftover in leftovers:  # of a process that ended in the middle and had the same number
        leftover.unlink(missing_ok=True)
    try:
        with closing(sqlite3.connect(aside)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = OFF")  # of this connection only
            set_up(conn)
            conn.commit()
        with open(aside, "r+b") as f:
            os.fsync(f.fileno())
        # Left by a file someone deleted: SQLite would write its pages into the new one.
        stale = [f for end in ("-wal", "-shm") if (f := path.with_name(path.name + end)).exists()]
        if stale and not path.exists():
            for f in stale:
                f.unlink(missing_ok=True)
        try:
            os.link(aside, path)  # unlike rename, never replaces one on any system
        except FileExistsError:  # another thread or process got there first
            pass
    finally:
        for leftover in leftovers:
            leftover.unlink(missing_ok=True)
