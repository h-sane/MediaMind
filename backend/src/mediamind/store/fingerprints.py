"""Global fingerprint index (docs/WATCHDOG_PLAN.md D3): every file MediaMind has hashed, in any
library, by absolute path, so an arrival in a watched folder is recognised as a copy of a file
anywhere else.

Filled from `core.ingest.store_file_cache` (the single place a file's hash is written) through a
buffer flushed in batches, so a 20,000-file scan costs a few dozen global-database commits, not
one per file. `backfill` fills it once per start from the libraries' own indexes.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

from mediamind.store import global_people as gp_store

logger = logging.getLogger(__name__)

# Mirrors core.dedupe.DEFAULT_NEAR_THRESHOLD (Hamming distance between 64-bit perceptual hashes).
LOOKALIKE_DISTANCE = 5

_FLUSH_ROWS = 500
_FLUSH_SECONDS = 5.0

_buffer: list[tuple[str, str, str, int, str | None]] = []  # (root, abs path, hash, size, phash)
_lock = threading.Lock()
_last_flush = time.monotonic()


def tells_apart(phash: str) -> bool:
    """False for a picture with nothing to compare (a black frame, a blank page): its hash is
    almost all zeros and would "match" every other flat picture."""
    return bin(int(phash, 16)).count("1") >= 8


def note(library_root: Path, abs_path: Path, content_hash: str, size: int, phash: str | None) -> None:
    """Remember a freshly hashed file; written to the global index with the next flush."""
    global _last_flush
    with _lock:
        _buffer.append((str(library_root), str(abs_path), content_hash, size, phash))
        due = len(_buffer) >= _FLUSH_ROWS or time.monotonic() - _last_flush >= _FLUSH_SECONDS
    if due:
        flush()


def _library_of(path: str, libs) -> str | None:
    """The deepest registered library containing `path`."""
    best = None
    p = Path(path)
    for lib in libs:
        if p == lib.root or p.is_relative_to(lib.root):
            if best is None or len(lib.root.parts) > len(best.root.parts):
                best = lib
    return best.id if best else None


def _registered():
    from mediamind.core.libraries import LibraryRegistry

    return LibraryRegistry().list()


def flush() -> None:
    """Write buffered fingerprints. Never raises: the global index is a convenience, a scan must
    never fail because of it."""
    global _last_flush
    with _lock:
        rows, _buffer[:] = list(_buffer), []
        _last_flush = time.monotonic()
    if not rows:
        return
    try:
        libs = _registered()
        ids = {root: _library_of(root, libs) for root in {r[0] for r in rows}}
        now = time.time()
        gp = gp_store.open_global_db()
        try:
            gp.executemany(
                "INSERT OR REPLACE INTO main.fingerprints (path, library_id, content_hash, size, phash, seen_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                [(path, ids[root], h, size, ph, now) for root, path, h, size, ph in rows])
            gp.commit()
        finally:
            gp.close()
    except Exception:
        logger.warning("fingerprints: flush of %d rows failed", len(rows), exc_info=True)


def backfill(libraries) -> int:
    """Copy every library's indexed hashes into the global index (existing rows win: they are
    newer). Reads only the off-drive indexes, never the libraries' drives, so an offline vault
    costs nothing. Returns the number of libraries read.

    Nothing to copy with the one index: the switch carried these rows over, and every file hashed
    since is noted as it is stored."""
    from mediamind.store.db import library_index_exists, open_library_db, reads_unified

    if reads_unified():
        return 0
    read = 0
    gp = gp_store.open_global_db()
    try:
        for lib in libraries:
            if not library_index_exists(lib.root):
                continue
            try:
                conn = open_library_db(lib.root)
                try:
                    rows = conn.execute(
                        "SELECT path, content_hash, size, phash FROM files WHERE content_hash IS NOT NULL").fetchall()
                finally:
                    conn.close()
            except sqlite3.Error:
                continue
            now = time.time()
            gp.executemany(
                "INSERT OR IGNORE INTO main.fingerprints (path, library_id, content_hash, size, phash, seen_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                [(str(lib.root / r["path"]), lib.id, r["content_hash"], r["size"], r["phash"], now) for r in rows])
            gp.commit()
            read += 1
    finally:
        gp.close()
    return read


def move_paths(gp: sqlite3.Connection, pairs: list[tuple[str, str]], libraries=None) -> None:
    """Files moved from the first path to the second keep their fingerprint at the new place."""
    if not pairs:
        return
    libs = libraries if libraries is not None else _registered()
    for src, dest in pairs:
        gp.execute("UPDATE OR REPLACE main.fingerprints SET path = ?, library_id = ? WHERE path = ?",
                   (str(dest), _library_of(str(dest), libs), str(src)))
    gp.commit()


def forget(gp: sqlite3.Connection, path: str) -> None:
    gp.execute("DELETE FROM main.fingerprints WHERE path = ?", (path,))
    gp.commit()


# --- the copy check -------------------------------------------------------------------------

@dataclass(frozen=True)
class Arrival:
    path: str  # absolute
    content_hash: str
    size: int
    phash: str | None


@dataclass(frozen=True)
class Copy:
    arrival: Arrival
    kind: str  # "exact" | "lookalike"
    other_path: str
    other_library_id: str | None


def _bits(phashes: list[str]) -> np.ndarray:
    return np.array([int(h, 16) for h in phashes], dtype=np.uint64)


def find_copies(gp: sqlite3.Connection, arrivals: list[Arrival],
                exists: Callable[[str, str | None], bool | None] | None = None) -> list[Copy]:
    """Arrivals that already exist somewhere else: the same content hash (exact), or for pictures a
    perceptual hash within LOOKALIKE_DISTANCE (look-alike), compared with every stored picture at
    once. Other files of the same batch don't count, and an index row whose file is gone is
    dropped on the way. `exists(path, library_id)` says whether the other file is still there
    (None: its drive is offline, trust the index)."""
    exists = exists or (lambda path, _lib: os.path.isfile(path))
    # ponytail: two copies arriving in one batch are both new (neither is checked against the
    # other); compare within the batch too if burst imports of duplicates show up.
    batch = {a.path for a in arrivals}
    found: list[Copy] = []
    rest: list[Arrival] = []
    for a in arrivals:
        hit = None
        for r in gp.execute("SELECT path, library_id, size FROM fingerprints WHERE content_hash = ?", (a.content_hash,)):
            if r["path"] in batch or (r["size"] is not None and a.size and r["size"] != a.size):
                continue
            there = exists(r["path"], r["library_id"])
            if there is False:
                forget(gp, r["path"])
                continue
            hit = r
            break
        if hit is not None:
            found.append(Copy(a, "exact", hit["path"], hit["library_id"]))
        elif a.phash and len(a.phash) == 16 and tells_apart(a.phash):
            rest.append(a)
    if not rest:
        return found
    stored = [r for r in gp.execute("SELECT path, library_id, phash FROM fingerprints WHERE phash IS NOT NULL")
              if len(r["phash"]) == 16 and r["path"] not in batch]
    if not stored:
        return found
    hashes = _bits([r["phash"] for r in stored])
    for a in rest:
        x = hashes ^ np.uint64(int(a.phash, 16))
        dist = np.unpackbits(x.view(np.uint8).reshape(-1, 8), axis=1).sum(axis=1)
        for i in np.argsort(dist, kind="stable"):
            if dist[i] > LOOKALIKE_DISTANCE:
                break
            there = exists(stored[i]["path"], stored[i]["library_id"])
            if there is False:
                continue
            found.append(Copy(a, "lookalike", stored[i]["path"], stored[i]["library_id"]))
            break
    return found


def has_full_hash(size: int) -> bool:
    """Whether any folder recorded a file of this size from all its bytes."""
    gp = gp_store.open_global_db()
    try:
        return gp.execute("SELECT 1 FROM fingerprints WHERE size = ? AND content_hash NOT LIKE 's1:%'",
                          (size,)).fetchone() is not None
    finally:
        gp.close()
