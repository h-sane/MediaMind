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

from mediamind.core import folder_choices
from mediamind.core.hashing import EMPTY_HASH
from mediamind.store import global_people as gp_store

logger = logging.getLogger(__name__)

# Mirrors core.dedupe.DEFAULT_NEAR_THRESHOLD (Hamming distance between 64-bit perceptual hashes).
LOOKALIKE_DISTANCE = 5

MAX_COPIES = 20  # of one file: past that it is a burst or a blank, not copies to go through

SKIP = "skip"  # an `exists` answer: not a copy to count on, but nothing to forget either

_FLUSH_ROWS = 500
_FLUSH_SECONDS = 5.0

_buffer: list[tuple[str, str, str, int, str | None]] = []  # (root, abs path, hash, size, phash)
_lock = threading.Lock()
_last_flush = time.monotonic()
_RETRY_S = 30.0  # after a write that found the index busy
_not_before = 0.0
# Held while rows are on their way from the buffer to the index: whoever reads the index next waits
# for them, or a copy check misses the files another thread is just writing.
_writing = threading.Lock()


def tells_apart(phash: str) -> bool:
    """False for a picture with nothing to compare (a black frame, a blank page): its hash is
    almost all zeros and would "match" every other flat picture."""
    return bin(int(phash, 16)).count("1") >= 8


def note(library_root: Path, abs_path: Path, content_hash: str, size: int, phash: str | None) -> None:
    """Remember a freshly hashed file; written to the global index with the next flush."""
    global _last_flush
    with _lock:
        _buffer.append((str(library_root), str(abs_path), content_hash, size, phash))
        now = time.monotonic()
        due = now >= _not_before and (len(_buffer) >= _FLUSH_ROWS or now - _last_flush >= _FLUSH_SECONDS)
    if due and _writing.acquire(blocking=False):  # another thread is writing: these go with the next
        try:
            _write()
        finally:
            _writing.release()


def note_all(rows: list[tuple[str, str, str, int, str | None]]) -> None:
    """`note` for many files at once, (root, absolute path, hash, size, phash) each: one write."""
    with _lock:
        _buffer.extend(rows)
    flush()


def _roots(libs) -> dict[str, str]:
    return {os.path.normcase(str(lib.root)).rstrip("\\/"): lib.id for lib in libs}


def _library_of(path: str, roots: dict[str, str]) -> str | None:
    """The deepest registered library containing `path`."""
    at = os.path.normcase(str(path)).rstrip("\\/")
    while at not in roots:
        up = os.path.dirname(at).rstrip("\\/")
        if not up or up == at:
            return None
        at = up
    return roots[at]


def _registered():
    from mediamind.core.libraries import LibraryRegistry

    return LibraryRegistry().list()


def flush() -> None:
    """Write buffered fingerprints; afterwards the index has every file noted before the call. Not
    with unsaved changes of your own: another thread may be waiting for them to write its rows."""
    with _writing:
        _write()


def _write() -> None:
    """Never raises: a scan must never fail because of this. Rows that found the index busy stay
    in the buffer; dropped, copies of those files would never be noticed again."""
    global _last_flush, _not_before
    with _lock:
        rows, _buffer[:] = list(_buffer), []
        _last_flush = time.monotonic()
    if not rows:
        return
    try:
        libs = _registered()
        roots = _roots(libs)
        ids = {root: _library_of(root, roots) for root in {r[0] for r in rows}}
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
    except sqlite3.OperationalError:
        with _lock:
            _buffer[:0] = rows  # before the newer ones, which win
            _not_before = time.monotonic() + _RETRY_S
        logger.warning("fingerprints: %d rows not saved yet; they go with the next ones", len(rows), exc_info=True)
    except Exception:
        logger.exception("fingerprints: flush of %d rows failed", len(rows))


def backfill(libraries) -> int:
    """Copy every library's indexed hashes into the global index (existing rows win: they are
    newer). Reads only the off-drive indexes, never the libraries' drives, so an offline vault
    costs nothing. Returns the number of libraries read.

    With the one index only what is missing: every file hashed is noted as it is stored, but an
    engine that is ended in the middle of a scan takes the last seconds of notes with it."""
    from mediamind.store.db import library_index_exists, open_library_db, reads_unified

    missing = ("" if not reads_unified() else " AND size > 0 AND NOT EXISTS"
               " (SELECT 1 FROM main.fingerprints p WHERE p.content_hash = files.content_hash)")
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
                        "SELECT path, content_hash, size, phash FROM files WHERE content_hash IS NOT NULL" + missing).fetchall()
                finally:
                    conn.close()
            except sqlite3.Error:
                continue
            read += 1
            if not rows:
                continue
            if missing:
                logger.info("fingerprints: %d files of %s had none; added", len(rows), lib.name)
            now = time.time()
            gp.executemany(
                f"INSERT OR {'REPLACE' if missing else 'IGNORE'} INTO main.fingerprints (path, library_id, content_hash, size, phash, seen_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                [(str(lib.root / r["path"]), lib.id, r["content_hash"], r["size"], r["phash"], now) for r in rows])
            gp.commit()
    finally:
        gp.close()
    return read


def move_paths(gp: sqlite3.Connection, pairs: list[tuple[str, str]], libraries=None) -> None:
    """Files moved from the first path to the second keep their fingerprint at the new place."""
    if not pairs:
        return
    roots = _roots(libraries if libraries is not None else _registered())
    for src, dest in pairs:
        gp.execute("UPDATE OR REPLACE main.fingerprints SET path = ?, library_id = ? WHERE path = ?",
                   (str(dest), _library_of(str(dest), roots), str(src)))
        if folder_choices.ignored_at(dest):
            gp.execute("DELETE FROM main.fingerprints WHERE path = ?", (str(dest),))
    gp.commit()


def forget(gp: sqlite3.Connection, path: str) -> None:
    gp.execute("DELETE FROM main.fingerprints WHERE path = ?", (path,))
    gp.commit()


def forget_empty(gp: sqlite3.Connection, dry_run: bool) -> int:
    """Rows recorded while a file was still empty. Returns how many there are."""
    if dry_run:
        return gp.execute("SELECT COUNT(*) FROM fingerprints WHERE content_hash = ?", (EMPTY_HASH,)).fetchone()[0]
    n = gp.execute("DELETE FROM main.fingerprints WHERE content_hash = ?", (EMPTY_HASH,)).rowcount
    gp.commit()
    return n


# --- the copy check -------------------------------------------------------------------------

@dataclass(frozen=True)
class Arrival:
    path: str  # absolute
    content_hash: str
    size: int
    phash: str | None
    library_id: str | None = None  # its own folder: a copy there is preferred to one elsewhere


@dataclass(frozen=True)
class Copy:
    arrival: Arrival
    kind: str  # "exact" | "lookalike"; for videos (core/video_copies.py) also "same" | "longer"
    other_path: str
    other_library_id: str | None


def _bits(phashes: list[str]) -> np.ndarray:
    return np.array([int(h, 16) for h in phashes], dtype=np.uint64)


def find_copies(gp: sqlite3.Connection, arrivals: list[Arrival],
                exists: Callable[[str, str | None], bool | None] | None = None) -> list[Copy]:
    """Arrivals that already exist somewhere else, with every file they copy (at most MAX_COPIES):
    the same content hash (exact), and for pictures a perceptual hash within LOOKALIKE_DISTANCE
    (look-alike), compared with every stored picture at once. Exact ones first, then the nearest;
    copies in the file's own folder before those elsewhere. Other files of the same batch don't count, and an index row whose file is gone is
    dropped on the way. `exists(path, library_id)` says whether the other file is still there
    (None: its drive is offline, trust the index; SKIP: offline, and the index no longer has it)."""
    exists = exists or (lambda path, _lib: os.path.isfile(path))
    # Files of one batch are not checked against each other here: core.arrivals pairs those
    # (they are in one folder), so neither is reported as a copy of the other.
    batch = {a.path for a in arrivals}
    found: list[Copy] = []
    rest: list[tuple[Arrival, set[str]]] = []
    for a in arrivals:
        if not a.size:
            continue  # an empty file is no copy of anything
        hits: set[str] = set()
        rows = gp.execute("SELECT path, library_id, size FROM fingerprints WHERE content_hash = ?", (a.content_hash,)).fetchall()
        # A copy in the file's own folder first: that one goes on the folder's Duplicates page.
        for r in sorted(rows, key=lambda r: r["library_id"] != a.library_id):
            if r["path"] in batch or (r["size"] is not None and a.size and r["size"] != a.size):
                continue
            there = exists(r["path"], r["library_id"])
            if there == SKIP:
                continue
            if there is False:
                forget(gp, r["path"])
                continue
            hits.add(r["path"])
            found.append(Copy(a, "exact", r["path"], r["library_id"]))
            if len(hits) >= MAX_COPIES:
                break
        if len(hits) < MAX_COPIES and a.phash and len(a.phash) == 16 and tells_apart(a.phash):
            rest.append((a, hits))
    if not rest:
        return found
    rowids, hashes = _picture_hashes(gp)
    if not len(rowids):
        return found
    for a, hits in rest:
        target = int(a.phash, 16)
        dist = hamming(hashes, target)
        close = np.nonzero(dist <= LOOKALIKE_DISTANCE)[0]
        alike = []
        for i in close[np.argsort(dist[close], kind="stable")]:
            # The cached hash may be older than the row: the row decides.
            r = gp.execute("SELECT path, library_id, phash FROM fingerprints WHERE rowid = ?", (int(rowids[i]),)).fetchone()
            if r is None or r["path"] in batch or r["path"] in hits or not _hash16(r["phash"]) \
                    or bin(int(r["phash"], 16) ^ target).count("1") > LOOKALIKE_DISTANCE:
                continue
            if exists(r["path"], r["library_id"]) in (False, SKIP):
                continue
            hits.add(r["path"])
            alike.append(Copy(a, "lookalike", r["path"], r["library_id"]))
            if len(hits) >= MAX_COPIES:
                break
        found += sorted(alike, key=lambda c: c.other_library_id != a.library_id)
    return found


_popcount = getattr(np, "bitwise_count", None)  # numpy 2.0+: one instruction a hash


def hamming(hashes: np.ndarray, target: int) -> np.ndarray:
    """How many bits each of `hashes` (uint64) differs from `target`, all at once: about 1 ms
    for a million pictures, so no search tree is needed."""
    x = hashes ^ np.uint64(target)
    if _popcount is not None:
        return _popcount(x)
    return np.unpackbits(x.view(np.uint8).reshape(-1, 8), axis=1).sum(axis=1)


def _hash16(text: str | None) -> bool:
    if not text or len(text) != 16:
        return False
    try:
        int(text, 16)
        return True
    except ValueError:
        return False


# Every stored picture hash as one array, kept between copy checks and topped up with the rows
# written since (by rowid): reading and parsing all of them again cost ~8 µs a row per batch
# (0.8 s a batch with 100,000 pictures). A row replaced or deleted since is checked at a hit.
_hashes_lock = threading.Lock()
_hashes: dict[str, tuple[int, np.ndarray, np.ndarray]] = {}  # database file -> last rowid, rowids, hashes


def _picture_hashes(gp: sqlite3.Connection) -> tuple[np.ndarray, np.ndarray]:
    key = next((r[2] for r in gp.execute("PRAGMA database_list") if r[1] == "main"), "") or ""
    with _hashes_lock:
        last, rowids, bits = _hashes.get(key, (0, np.empty(0, np.int64), np.empty(0, np.uint64)))
        top = gp.execute("SELECT MAX(rowid) FROM fingerprints").fetchone()[0] or 0
        if top < last:  # the table was made again
            last, rowids, bits = 0, np.empty(0, np.int64), np.empty(0, np.uint64)
        rows = [(r[0], r[1]) for r in gp.execute(
            "SELECT rowid, phash FROM fingerprints WHERE rowid > ? AND rowid <= ? AND phash IS NOT NULL", (last, top))
            if _hash16(r[1])]
        if rows:
            rowids = np.concatenate([rowids, np.array([i for i, _ in rows], np.int64)])
            bits = np.concatenate([bits, _bits([h for _, h in rows])])
        _hashes[key] = (top, rowids, bits)
        return rowids, bits


def warm() -> None:
    """Read every stored picture hash once at start, so the first new file is checked as fast as
    the rest (about 1.5 s for a million pictures, off the watcher's path)."""
    try:
        gp = gp_store.open_global_db()
        try:
            _picture_hashes(gp)
        finally:
            gp.close()
    except sqlite3.Error:
        logger.warning("Picture hashes not read ahead; the first copy check reads them", exc_info=True)


def has_full_hash(size: int) -> bool:
    """Whether any folder recorded a file of this size from all its bytes."""
    gp = gp_store.open_global_db()
    try:
        return gp.execute("SELECT 1 FROM fingerprints WHERE size = ? AND content_hash NOT LIKE 's1:%'",
                          (size,)).fetchone() is not None
    finally:
        gp.close()
