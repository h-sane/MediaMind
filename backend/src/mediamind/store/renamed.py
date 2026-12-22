"""A file renamed or moved outside the app keeps its name, size and date. Its old record in this
folder's index is found by those, so the file is not read again. No other folder's index is opened."""

from __future__ import annotations

import logging
import os
import sqlite3
from pathlib import Path

from mediamind.core.hashing import is_sampled
from mediamind.core.scanner import KIND_VIDEO, ScannedFile
from mediamind.store import fingerprints
from mediamind.store.file_lookup import same_date
from mediamind.store.persons import upsert_file

logger = logging.getLogger("mediamind.renamed")


def adopt_renamed(conn: sqlite3.Connection, library_root: Path, files: list[ScannedFile]) -> None:
    """Give each of `files` that has no record the one its old path left behind."""
    root = Path(library_root)
    base = str(root).rstrip("\\/")
    wanted = {os.path.normcase(str(f.path)): f for f in files}
    here = os.path.normcase(str(root)) + os.sep
    # `root / path` built as a string: this runs for every row of the index.
    full = lambda rel: os.path.normcase(f"{base}{os.sep}{rel}")  # noqa: E731

    known: set[str] = set()  # wanted paths whose record already has a hash
    gone: dict[tuple, dict] = {}  # (name, size, date) -> record whose file is no longer there
    for row in map(dict, conn.execute("SELECT * FROM files")):
        path = full(row["path"])
        if path in wanted:
            if row["content_hash"]:
                known.add(path)
        elif path.startswith(here) and row["content_hash"]:
            gone[(os.path.basename(path), row["size"], row["mtime"])] = row

    printed: dict[str, tuple] = {}  # path -> (size, date) of its video fingerprint
    old_prints: dict[tuple, dict] = {}
    for row in map(dict, conn.execute("SELECT * FROM video_signatures")):
        path = full(row["path"])
        printed[path] = (row["size"], row["mtime"])
        if path.startswith(here) and path not in wanted:
            old_prints[(os.path.basename(path), row["size"], row["mtime"])] = row

    signatures = 0
    found: list[tuple] = []  # fingerprints to note once the write lock is released
    for path, f in wanted.items():
        key = (os.path.basename(path), f.size, f.mtime)
        rel = f.path.relative_to(root).as_posix()
        old = gone.get(key) if path not in known else None
        if old is not None:
            content = old["content_hash"]
            upsert_file(conn, rel, f.kind, f.size, f.mtime, content, None, phash=old["phash"],
                        full_hash=old["full_hash"] if is_sampled(content) else None,
                        width=old["width"], height=old["height"])
            found.append((root, f.path, content, f.size, old["phash"] or None))
        row = old_prints.get(key)
        if row is not None and f.kind == KIND_VIDEO and not (
                (have := printed.get(path)) and have[0] == f.size and same_date(have[1], f.mtime)):
            from mediamind.store.duplicates import store_video_signatures

            store_video_signatures(conn, [(rel, f.size, f.mtime, row["signature"])], tails=row.get("tails"))
            signatures += 1
    conn.commit()
    # note() writes through its own connection, which in one-index mode is the same file.
    for args in found:
        fingerprints.note(*args)
    if found or signatures:
        logger.info("%d renamed files and %d video fingerprints found again; not read again",
                    len(found), signatures)
