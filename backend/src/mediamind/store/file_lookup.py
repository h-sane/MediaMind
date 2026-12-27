"""Finding a file's row from its path inside the library.

Every lookup by path goes through here, so the unified index (ADR-0013) changes one place:
it matches on `(volume, path_key)` where this folder-index matches on `path`.
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Sequence


# A vault keeps a file's date to the millisecond, a local drive to 100 ns: the same file, moved
# there, must not look changed (two in three did, and were read through again at every check).
SAME_DATE_S = 0.002


def same_date(a: float, b: float) -> bool:
    return abs(a - b) <= SAME_DATE_S


def path_key(rel: str) -> str:
    """The comparison form of a path: the unified index's `path_key` column (casefolded)."""
    return rel.casefold()


def at_paths(conn: sqlite3.Connection, rels: Sequence[str], alias: str = "") -> tuple[str, tuple]:
    """(SQL condition on a `files` row, its values) for the files at any of `rels`."""
    marks = ",".join("?" * len(rels))
    volume = getattr(conn, "volume_id", None)
    if volume is None:
        return f"{alias}path IN ({marks})", tuple(rels)
    # The app-wide index: the view's `path` is computed, so ask the table, which indexes the key.
    return (f"{alias}id IN (SELECT id FROM main.files WHERE volume_id = ? AND path_key IN ({marks}))",
            (volume, *(conn.key_prefix + path_key(rel) for rel in rels)))


def indexed_media(path: str) -> sqlite3.Row | None:
    """(kind, size, mtime, content_hash) of the file at the absolute `path`, from the app-wide
    index alone: the file's drive is not touched. None when it is not in it (or there is none)."""
    from mediamind.core import volumes
    from mediamind.store import unified_views
    from mediamind.store.db import reads_unified

    if not reads_unified():
        return None
    key, _, inside = volumes.locate(Path(path))
    try:
        index = unified_views.open_index()
    except FileNotFoundError:
        return None
    with closing(index) as conn:
        return conn.execute(
            "SELECT f.kind, f.size, f.mtime, f.content_hash FROM files f JOIN volumes v ON v.id = f.volume_id"
            " WHERE v.key = ? AND f.path_key = ?", (key, path_key(inside))).fetchone()


def named_media(kinds: Sequence[str]) -> list[sqlite3.Row]:
    """(volume root, path, kind, size, mtime, content_hash) of every file of `kinds` in the
    app-wide index that holds a named person's face, newest first."""
    from mediamind.store import unified_views
    from mediamind.store.db import reads_unified

    if not reads_unified():
        return []
    with closing(unified_views.open_index()) as conn:
        return conn.execute(
            "SELECT v.root, f.path, f.kind, f.size, f.mtime, f.content_hash FROM files f"
            " JOIN volumes v ON v.id = f.volume_id"
            f" WHERE f.kind IN ({','.join('?' * len(kinds))})"
            " AND EXISTS (SELECT 1 FROM faces a JOIN persons p ON p.id = a.person_id"
            " WHERE a.file_id = f.id AND p.name IS NOT NULL)"
            " ORDER BY f.mtime DESC", tuple(kinds)).fetchall()


def faces_in_order() -> list[sqlite3.Row]:
    """(volume root, path, kind, size, content_hash, frame_no, bbox) of every face in the app-wide
    index, in the order a page is likely to show them: the face each person is shown by and the
    open questions, then named people's faces, then the rest."""
    from mediamind.store import unified_views
    from mediamind.store.db import reads_unified

    if not reads_unified():
        return []
    with closing(unified_views.open_index()) as conn:
        return conn.execute(
            "SELECT v.root, f.path, f.kind, f.size, f.content_hash, a.frame_no,"
            " a.bbox_x1, a.bbox_y1, a.bbox_x2, a.bbox_y2 FROM ("
            "  SELECT *, ROW_NUMBER() OVER (PARTITION BY person_id ORDER BY confidence DESC, id) AS nth FROM faces) a"
            " JOIN files f ON f.id = a.file_id JOIN volumes v ON v.id = f.volume_id"
            " LEFT JOIN persons p ON p.id = a.person_id"
            " WHERE f.content_hash IS NOT NULL"
            " ORDER BY CASE WHEN (a.person_id IS NOT NULL AND a.nth = 1)"
            "   OR a.id IN (SELECT face_id FROM pending_matches WHERE decision IS NULL) THEN 0"
            " WHEN p.name IS NOT NULL THEN 1 ELSE 2 END, f.mtime DESC").fetchall()


def file_row_for(conn: sqlite3.Connection, rel: str, columns: str = "id") -> sqlite3.Row | None:
    """The `files` row at `rel` with the named columns, or None."""
    where, values = at_paths(conn, [rel])
    return conn.execute(f"SELECT {columns} FROM files WHERE {where}", values).fetchone()


def file_id_for(conn: sqlite3.Connection, rel: str) -> int | None:
    row = file_row_for(conn, rel)
    return None if row is None else int(row["id"])


def file_rows_for(conn: sqlite3.Connection, rels: Sequence[str], columns: str = "id") -> list[sqlite3.Row]:
    """The `files` rows at any of `rels`."""
    if not rels:
        return []
    where, values = at_paths(conn, rels)
    return conn.execute(f"SELECT {columns} FROM files WHERE {where}", values).fetchall()


def newest_face_id_in(conn: sqlite3.Connection, rel: str) -> int | None:
    """The highest face id found in the file at `rel`."""
    where, values = at_paths(conn, [rel], "fi.")
    row = conn.execute(
        f"SELECT f.id FROM faces f JOIN files fi ON fi.id = f.file_id WHERE {where} ORDER BY f.id DESC LIMIT 1",
        values).fetchone()
    return None if row is None else int(row["id"])


def faces_at(conn: sqlite3.Connection, rel: str, provider_id: str, frame_no: int) -> list[sqlite3.Row]:
    """Every face the provider found on that frame of the file at `rel`, with its person's name.
    The name comes from the table itself: a face's person is the same person in every view, and
    the one index's view of a folder's people costs tens of ms per query."""
    where, values = at_paths(conn, [rel], "fi.")
    return conn.execute(
        f"""SELECT f.id, p.name, f.bbox_x1, f.bbox_y1, f.bbox_x2, f.bbox_y2
            FROM faces f JOIN files fi ON fi.id = f.file_id LEFT JOIN main.persons p ON p.id = f.person_id
            WHERE {where} AND f.provider_id = ? AND f.frame_no = ?""", (*values, provider_id, frame_no)).fetchall()
