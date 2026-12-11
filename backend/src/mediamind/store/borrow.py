"""What is already known about a file, brought into this folder's index before any of it is read.

Until the one-index switch each folder has its own index, so a folder scanned inside or around this
one holds hashes, video fingerprints and found faces this index has never seen. A file renamed or
moved outside the app keeps its name, size and date, so its record is found again too, in either
kind of index.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from mediamind.config import app_data_dir, library_index_db_path
from mediamind.core.hashing import is_sampled
from mediamind.core.libraries import LibraryRegistry
from mediamind.core.scanner import KIND_IMAGE, KIND_VIDEO, ScannedFile
from mediamind.store import face_writes, fingerprints
from mediamind.store.db import reads_unified
from mediamind.store.persons import upsert_file

logger = logging.getLogger("mediamind.borrow")

_FACTS = ("content_hash", "phash", "full_hash", "width", "height")


def _key(path: Path | str) -> str:
    return os.path.normcase(str(path))


def _under(root: str, rel: str) -> str:
    """`_key(root / rel)` without building a path: this runs for every row of every index."""
    return os.path.normcase(f"{root}{os.sep}{rel}")


def _read_only(index: Path) -> sqlite3.Connection | None:
    """Another folder's index, read from app data: its drive is never touched."""
    if not index.exists():
        return None
    try:
        conn = sqlite3.connect(f"{index.as_uri()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        return conn
    except sqlite3.Error:
        logger.info("an index could not be opened to borrow from it", exc_info=True)
        return None


def _overlapping(here: Path):
    """(root, connection) for every registered folder inside or around `here`."""
    for library in LibraryRegistry().list():
        root = library.root
        if _key(root) == _key(here) or not (root.is_relative_to(here) or here.is_relative_to(root)):
            continue
        conn = _read_only(library_index_db_path(root))
        if conn is not None:
            with closing(conn):
                yield root, conn


def _rows(conn: sqlite3.Connection, table: str) -> list[dict]:
    try:
        return [dict(r) for r in conn.execute(f"SELECT * FROM {table}")]
    except sqlite3.Error:
        logger.info("could not read %s while borrowing", table, exc_info=True)
        return []


def _full(row: dict) -> str | None:
    """The hash of every byte, if the record has one."""
    h = row.get("content_hash")
    return h if h and not is_sampled(h) else row.get("full_hash")


def _merge(mine: dict | None, theirs: list[dict]) -> dict:
    """One record from what this index and the others hold. This index's own hash is never changed:
    names and found faces are filed under it."""
    out = {name: (mine or {}).get(name) for name in _FACTS}
    # A sampled hash first: it is what a face scan filed the video's faces under. The full hash is
    # kept beside it.
    for row in sorted(theirs, key=lambda r: not is_sampled(r.get("content_hash"))):
        for name in ("content_hash", "phash", "width", "height"):
            if out[name] is None:
                out[name] = row.get(name)
        if out["full_hash"] is None and is_sampled(out["content_hash"]):
            out["full_hash"] = _full(row)
    return out


def adopt_files(conn: sqlite3.Connection, library_root: Path, files: list[ScannedFile]) -> None:
    """Copy into `conn` the hashes, picture facts and video fingerprints of `files` that are known
    from another folder's index, or from where the file was before it was renamed or moved."""
    if not files:
        return
    root = Path(library_root)
    wanted = {_key(f.path): f for f in files}
    here = _key(root) + os.sep
    sources: list[tuple[Path, sqlite3.Connection]] = [(root, conn)]
    mine: dict[str, dict] = {}
    donors: dict[str, list[dict]] = {}
    gone: dict[tuple, list[dict]] = {}  # (name, size, date) of records whose file is no longer there
    prints: dict[str, tuple] = {}  # path -> (size, mtime, signature, tails) held by this index
    lent: dict[str, dict] = {}  # path or (name, size, date) -> a fingerprint held elsewhere

    def collect(source_root: Path, source: sqlite3.Connection, own: bool) -> None:
        base = str(source_root).rstrip("\\/")
        for row in _rows(source, "files"):
            path = _under(base, row["path"])
            f = wanted.get(path)
            if f is not None:
                if (row["size"], row["mtime"]) == (f.size, f.mtime):
                    if own:
                        mine[path] = row
                    else:
                        donors.setdefault(path, []).append(row)
            elif path.startswith(here) and path not in wanted:
                gone.setdefault((os.path.basename(path), row["size"], row["mtime"]), []).append(row)
        for row in _rows(source, "video_signatures"):
            path = _under(base, row["path"])
            if own:
                prints[path] = (row["size"], row["mtime"])
            else:
                lent.setdefault((path, row["size"], row["mtime"]), row)
            if path.startswith(here) and path not in wanted:
                lent.setdefault((os.path.basename(path), row["size"], row["mtime"]), row)

    collect(*sources[0], own=True)
    incomplete = any(
        (row := mine.get(path)) is None or not row.get("content_hash")
        or (f.kind == KIND_IMAGE and row.get("phash") is None)
        or (f.kind == KIND_VIDEO and prints.get(path) != (f.size, f.mtime))
        for path, f in wanted.items())
    # Other folders are only read when this one lacks something. The app-wide index already holds
    # every folder's records.
    if incomplete and not reads_unified():
        for other_root, other in _overlapping(root):
            collect(other_root, other, own=False)

    adopted = signatures = 0
    for path, f in wanted.items():
        have = mine.get(path)
        others = donors.get(path, [])
        if have is None or not have.get("content_hash"):
            others = others + gone.get((os.path.basename(path), f.size, f.mtime), [])
        facts = _merge(have, others)
        rel = f.path.relative_to(root).as_posix()
        if facts["content_hash"] and any(facts[n] != (have or {}).get(n) for n in _FACTS):
            upsert_file(conn, rel, f.kind, f.size, f.mtime, facts["content_hash"], None,
                        phash=facts["phash"], full_hash=facts["full_hash"],
                        width=facts["width"], height=facts["height"])
            fingerprints.note(root, f.path, facts["content_hash"], f.size, facts["phash"] or None)
            adopted += 1
        if f.kind == KIND_VIDEO and prints.get(path) != (f.size, f.mtime):
            row = lent.get((path, f.size, f.mtime)) or lent.get((os.path.basename(path), f.size, f.mtime))
            if row is not None:
                _store_signature(conn, rel, row)
                signatures += 1
    conn.commit()
    if adopted or signatures:
        logger.info("%d files and %d video fingerprints already known from other records; not read again",
                    adopted, signatures)


def _store_signature(conn: sqlite3.Connection, rel: str, row: dict) -> None:
    from mediamind.store.duplicates import store_video_signatures

    store_video_signatures(conn, [(rel, row["size"], row["mtime"], row["signature"])], tails=row.get("tails"))


def adopt_faces(conn: sqlite3.Connection, hashes: list[str], provider_id: str) -> None:
    """Faces another folder's scan already found in the same content: copied, so the face model
    does not look at the picture again."""
    if reads_unified() or not hashes:
        return
    searched = "SELECT DISTINCT content_hash FROM embeddings WHERE provider_id = ?"
    missing = {h for h in hashes if h} - {r[0] for r in conn.execute(searched, (provider_id,))}
    if not missing:
        return
    own = _key(conn.execute("PRAGMA database_list").fetchone()[2])
    found = 0
    for index in (app_data_dir() / "library_index").glob("*/index.db"):
        if not missing:
            break
        if _key(index) == own or (other := _read_only(index)) is None:
            continue
        rows: dict[str, list[tuple]] = {}
        with closing(other):
            try:
                there = list(missing & {r[0] for r in other.execute(searched, (provider_id,))})
                for start in range(0, len(there), 500):
                    chunk = there[start:start + 500]
                    for r in other.execute(
                            "SELECT content_hash, provider_id, vector, dim, frame_no, bbox_x1, bbox_y1, bbox_x2, bbox_y2"
                            f" FROM embeddings WHERE provider_id = ? AND content_hash IN ({','.join('?' * len(chunk))})",
                            (provider_id, *chunk)):
                        rows.setdefault(r[0], []).append(tuple(r)[1:])
            except sqlite3.Error:
                logger.info("could not read faces while borrowing", exc_info=True)
                continue
        for content_hash, faces in rows.items():
            face_writes.add_embeddings(conn, content_hash, faces)
            missing.discard(content_hash)
            found += 1
    conn.commit()
    if found:
        logger.info("faces of %d files already found by another folder's scan; not searched again", found)
