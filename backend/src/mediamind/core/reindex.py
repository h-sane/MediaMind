"""Keep the index right when files move between folders, so a move never costs an answer.

A moved file keeps its row when it stays inside its library. When it lands in another library,
what the user taught about it travels with it: the names on its faces (face_assignments), the Nos
(rejected_matches) and the found faces (the embeddings cache), all keyed by content hash, with
people matched by name. The file is then indexed there at once, from those caches (no decoding, no
face model), even when that folder isn't watched. A person stays one set across every folder.

Knowledge is copied, never taken away: the source keeps its rows keyed by content hash, so an Undo
that brings the file back finds its names again. Used by placement.execute_moves and by the undo
of a move (core/global_people.execute_undo), which passes the pairs the other way round.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from functools import lru_cache
from pathlib import Path

from mediamind.core.faces.teach import _ensure_person
from mediamind.store import face_assignments, rejected_matches
from mediamind.store.db import open_library_db

logger = logging.getLogger(__name__)


@lru_cache(maxsize=4096)
def _real_dir(folder: str) -> str:
    """A folder resolved once (a vault's drive letter -> its network name), case kept."""
    try:
        return str(Path(folder).resolve())
    except OSError:
        return os.path.normpath(folder)


def _relpath(path: str, root: Path) -> str | None:
    """`path` relative to the library `root` (posix, as the index stores it), or None outside it."""
    full = os.path.join(_real_dir(os.path.dirname(str(path))), os.path.basename(str(path)))
    r = _real_dir(str(root)).rstrip("\\/")
    if not os.path.normcase(full).startswith(os.path.normcase(r) + os.sep):
        return None
    return Path(full[len(r) + 1:]).as_posix()


def _knowledge(conn: sqlite3.Connection, rel: str) -> dict | None:
    """What this library knows about one file, to hand to another library."""
    f = conn.execute("SELECT kind, size, mtime, content_hash, decoded_ok, phash FROM files WHERE path = ?",
                     (rel,)).fetchone()
    if f is None or not f["content_hash"]:
        return None
    h = f["content_hash"]
    names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM persons WHERE name IS NOT NULL")}
    return {
        "file": dict(f),
        "assignments": [(r["provider_id"], (r["bbox_x1"], r["bbox_y1"], r["bbox_x2"], r["bbox_y2"]),
                         names[r["person_id"]], r["source"], r["frame_no"])
                        for r in conn.execute("SELECT * FROM face_assignments WHERE content_hash = ?", (h,))
                        if r["person_id"] in names],
        "nos": [(r["provider_id"], (r["bbox_x1"], r["bbox_y1"], r["bbox_x2"], r["bbox_y2"]), names[r["person_id"]], r["frame_no"])
                for r in conn.execute("SELECT * FROM rejected_matches WHERE content_hash = ?", (h,))
                if r["person_id"] in names],
        "embeddings": [tuple(r) for r in conn.execute(
            "SELECT provider_id, vector, dim, frame_no, bbox_x1, bbox_y1, bbox_x2, bbox_y2"
            " FROM embeddings WHERE content_hash = ?", (h,))],
    }


def _receive(conn: sqlite3.Connection, root: Path, rel: str, k: dict) -> int:
    """Give this library what another one knew about a file that arrived at `rel`, then index it.
    Returns the number of names (face assignments) it received."""
    from mediamind.core.ingest import ingest_path
    from mediamind.store.persons import upsert_file

    h = k["file"]["content_hash"]
    have = {r["provider_id"] for r in conn.execute("SELECT DISTINCT provider_id FROM embeddings WHERE content_hash = ?", (h,))}
    conn.executemany(
        "INSERT INTO embeddings (content_hash, provider_id, vector, dim, frame_no, bbox_x1, bbox_y1, bbox_x2, bbox_y2)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(h, *e) for e in k["embeddings"] if e[0] not in have])
    for provider_id, bbox, name, source, frame_no in k["assignments"]:
        pid = _ensure_person(conn, provider_id, name)
        existing = face_assignments.assignments_for(conn, h, provider_id)
        prior = face_assignments.find_assignment(existing, bbox, frame_no)
        if prior is None or not (prior.source == "user" and source == "cluster"):  # never weaken an answer
            face_assignments.record_assignment(conn, h, provider_id, bbox, pid, source, existing, frame_no)
    said_no = {}
    for provider_id, bbox, name, frame_no in k["nos"]:
        pid = _ensure_person(conn, provider_id, name)
        loaded = said_no.setdefault(provider_id, rejected_matches.load(conn, provider_id))
        if not rejected_matches.is_rejected(loaded, h, bbox, pid, frame_no):
            rejected_matches.record(conn, h, provider_id, bbox, pid, frame_no)
    f = k["file"]
    # The hash cache: copy2 kept size and mtime, so indexing below reads nothing from the file.
    upsert_file(conn, rel, f["kind"], f["size"], f["mtime"], h, f["decoded_ok"], phash=f["phash"])
    conn.commit()
    for provider_id in {e[0] for e in k["embeddings"]}:
        ingest_path(conn, root, root / rel, provider=None, provider_id=provider_id, warm_thumbnail=False)
    return len(k["assignments"])


def reindex_moved(registry, pairs: list[tuple[str, str]]) -> dict:
    """Fix every registered library's index after files moved from pair[0] to pair[1] (absolute
    paths). A library holding both ends renames the row; one holding only the old place drops it
    (after the others took its knowledge); one holding only the new place receives and indexes it.
    An unreachable library is skipped and logged; it catches up on its next scan."""
    from mediamind.core import example_cache

    libs = registry.list()
    stats = {"renamed": 0, "received": 0, "names": 0, "dropped": 0, "skipped_libraries": 0}
    if not pairs:
        return stats
    conns: dict[str, sqlite3.Connection | None] = {}

    def conn_of(lib) -> sqlite3.Connection | None:
        if lib.id not in conns:
            try:
                conns[lib.id] = open_library_db(lib.root)
            except Exception:  # LibraryOffline and friends
                logger.warning("reindex: %s can't be opened, it catches up on its next scan", lib.name, exc_info=True)
                conns[lib.id] = None
                stats["skipped_libraries"] += 1
        return conns[lib.id]

    touched: set[str] = set()
    try:
        for src, dest in pairs:
            known = None
            leaving = []
            for lib in libs:
                old, new = _relpath(src, lib.root), _relpath(dest, lib.root)
                if old is None or (c := conn_of(lib)) is None:
                    continue
                if new is not None:
                    c.execute("DELETE FROM files WHERE path = ? AND path != ?", (new, old))
                    if c.execute("UPDATE files SET path = ? WHERE path = ?", (new, old)).rowcount:
                        stats["renamed"] += 1
                        touched.add(lib.id)
                else:
                    known = known or _knowledge(c, old)
                    leaving.append((lib, c, old))
            for lib in libs:
                new = _relpath(dest, lib.root)
                if new is None or _relpath(src, lib.root) is not None or known is None:
                    continue
                c = conn_of(lib)
                if c is None:
                    continue
                try:
                    stats["names"] += _receive(c, lib.root, new, known)
                    stats["received"] += 1
                    touched.add(lib.id)
                except sqlite3.Error:
                    logger.warning("reindex: %s couldn't take in %s", lib.name, Path(dest).name, exc_info=True)
            for lib, c, old in leaving:
                if c.execute("DELETE FROM files WHERE path = ?", (old,)).rowcount:
                    stats["dropped"] += 1
                    touched.add(lib.id)
        for c in conns.values():
            if c is not None:
                c.commit()
    finally:
        for c in conns.values():
            if c is not None:
                c.close()
    if touched:
        example_cache.refresh(registry, sorted(touched))
    logger.info("reindex after moving %d file(s): %d renamed, %d indexed where they landed (%d names carried),"
                " %d dropped where they left, %d folder(s) unreachable", len(pairs), stats["renamed"],
                stats["received"], stats["names"], stats["dropped"], stats["skipped_libraries"])
    return stats
