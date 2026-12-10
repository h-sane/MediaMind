"""Hashes already worked out for a folder's files by a scan of another folder.

Each folder keeps its own index, so a folder scanned inside (or around) this one holds results this
one never saw. The app-wide index has no such gap."""

from __future__ import annotations

import logging
import os
import sqlite3
from pathlib import Path

from mediamind.core.hashing import is_sampled
from mediamind.core.libraries import LibraryRegistry
from mediamind.core.scanner import KIND_IMAGE, ScannedFile
from mediamind.store.db import LibraryOffline, open_library_db, reads_unified

logger = logging.getLogger(__name__)


def _key(path: Path | str) -> str:
    return os.path.normcase(str(path))


def _overlapping(here: Path):
    """(root, connection) for every folder index inside or around `here`."""
    for library in LibraryRegistry().list():
        root = library.root
        if root == here or not (root.is_relative_to(here) or here.is_relative_to(root)):
            continue
        try:
            conn = open_library_db(root)
        except (LibraryOffline, OSError, sqlite3.Error):
            logger.info("dedupe: an overlapping folder's index could not be opened; not reusing it")
            continue
        try:
            yield root, conn
        finally:
            conn.close()


def borrowed(library_root: Path, wanted: list[ScannedFile]) -> dict[Path, tuple[str, str | None]]:
    """path -> (content_hash, phash) for each of `wanted` that another folder's index holds with the
    same size and date. A sampled hash is not proof of identical bytes, so it is not lent."""
    if reads_unified() or not wanted:
        return {}
    missing = {_key(f.path): f for f in wanted}
    out: dict[Path, tuple[str, str | None]] = {}
    for root, conn in _overlapping(Path(library_root)):
        for r in conn.execute("SELECT path, size, mtime, content_hash, phash FROM files "
                              "WHERE content_hash IS NOT NULL").fetchall():
            path = _key(root / r["path"])
            f = missing.get(path)
            if (f is None or r["size"] != f.size or r["mtime"] != f.mtime or is_sampled(r["content_hash"])
                    or (f.kind == KIND_IMAGE and r["phash"] is None)):
                continue
            out[f.path] = (r["content_hash"], r["phash"])
            del missing[path]
    return out


def borrowed_signatures(library_root: Path, wanted: list[tuple[Path, int, float]]) -> dict[Path, str]:
    """The same for video fingerprints: path -> fingerprint text, from (path, size, mtime)."""
    if reads_unified() or not wanted:
        return {}
    missing = {_key(path): (path, size, mtime) for path, size, mtime in wanted}
    out: dict[Path, str] = {}
    for root, conn in _overlapping(Path(library_root)):
        for r in conn.execute("SELECT path, size, mtime, signature FROM video_signatures").fetchall():
            key = _key(root / r["path"])
            hit = missing.get(key)
            if hit is not None and (r["size"], r["mtime"]) == hit[1:]:
                out[hit[0]] = r["signature"]
                del missing[key]
    return out
