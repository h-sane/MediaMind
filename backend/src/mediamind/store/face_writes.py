"""Every write the face scan, teaching and re-indexing make to a folder's index, in one place.

Callers keep the transaction: nothing here commits. Each statement names `main.<table>` so it is
clear which database it writes to once the app holds more than one."""
from __future__ import annotations

import sqlite3


def add_person(conn: sqlite3.Connection, auto_label: str, name: str | None, provider_id: str) -> int:
    return conn.execute(
        "INSERT INTO main.persons (auto_label, name, provider_id) VALUES (?, ?, ?)",
        (auto_label, name, provider_id)).lastrowid


def set_person_membership(conn: sqlite3.Connection, person_id: int, membership: str) -> int:
    return conn.execute("UPDATE main.persons SET membership = ? WHERE id = ?", (membership, person_id)).rowcount


def set_person_centroid(conn: sqlite3.Connection, person_id: int, centroid: bytes) -> None:
    conn.execute("UPDATE main.persons SET centroid = ? WHERE id = ?", (centroid, person_id))


def add_face(conn: sqlite3.Connection, file_id: int, provider_id: str, frame_no, bbox, embedding: bytes,
             person_id: int | None, confidence: float) -> int:
    return conn.execute(
        "INSERT INTO main.faces (file_id, provider_id, frame_no, bbox_x1, bbox_y1, bbox_x2, bbox_y2,"
        " embedding, person_id, confidence) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (file_id, provider_id, frame_no, bbox[0], bbox[1], bbox[2], bbox[3], embedding, person_id, confidence),
    ).lastrowid


def set_face_person(conn: sqlite3.Connection, face_id: int, person_id: int | None) -> None:
    conn.execute("UPDATE main.faces SET person_id = ? WHERE id = ?", (person_id, face_id))


def add_pending_match(conn: sqlite3.Connection, face_id: int, person_id: int, confidence: float,
                      decision: str | None = None) -> None:
    conn.execute(
        "INSERT INTO main.pending_matches (face_id, person_id, confidence, decision) VALUES (?, ?, ?, ?)",
        (face_id, person_id, confidence, decision))


def drop_open_questions_on_face(conn: sqlite3.Connection, face_id: int, answered_person_id: int) -> None:
    """Forget the face's unanswered "is this X?" questions, and any about the person it was just given."""
    conn.execute("DELETE FROM main.pending_matches WHERE face_id = ? AND (decision IS NULL OR person_id = ?)",
                 (face_id, answered_person_id))


def drop_open_questions_for_provider(conn: sqlite3.Connection, provider_id: str) -> None:
    conn.execute(
        "DELETE FROM main.pending_matches WHERE decision IS NULL"
        " AND face_id IN (SELECT id FROM main.faces WHERE provider_id = ?)", (provider_id,))


def delete_assignment(conn: sqlite3.Connection, assignment_id: int) -> None:
    conn.execute("DELETE FROM main.face_assignments WHERE id = ?", (assignment_id,))


def drop_cluster_assignments(conn: sqlite3.Connection, content_hash: str, provider_id: str, person_id: int,
                             frame_no) -> None:
    conn.execute(
        "DELETE FROM main.face_assignments WHERE content_hash = ? AND provider_id = ?"
        " AND person_id = ? AND source = 'cluster' AND (frame_no IS NULL OR frame_no = ?)",
        (content_hash, provider_id, person_id, frame_no))


def add_embeddings(conn: sqlite3.Connection, content_hash: str, rows: list[tuple]) -> None:
    """rows: (provider_id, vector, dim, frame_no, bbox_x1, bbox_y1, bbox_x2, bbox_y2)."""
    conn.executemany(
        "INSERT INTO main.embeddings (content_hash, provider_id, vector, dim, frame_no, bbox_x1, bbox_y1, bbox_x2, bbox_y2)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", [(content_hash, *r) for r in rows])


def prune_unseen(conn: sqlite3.Connection, provider_id: str, seen_file_ids: set[int]) -> None:
    """After a full walk: drop this provider's faces on files the walk did not reach, then the file
    rows that are unseen and hold no face of any provider. Goes through a temp table because
    `NOT IN (?, ?, ...)` passes SQLite's bound-parameter limit on large folders."""
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS _scan_seen_file_ids (file_id INTEGER PRIMARY KEY)")
    conn.execute("DELETE FROM temp._scan_seen_file_ids")
    conn.executemany("INSERT INTO temp._scan_seen_file_ids (file_id) VALUES (?)", [(f,) for f in seen_file_ids])
    conn.execute(
        "DELETE FROM main.faces WHERE provider_id = ? AND file_id NOT IN (SELECT file_id FROM temp._scan_seen_file_ids)",
        (provider_id,))
    conn.execute(
        "DELETE FROM main.files WHERE id NOT IN (SELECT file_id FROM temp._scan_seen_file_ids)"
        " AND id NOT IN (SELECT DISTINCT file_id FROM main.faces)")
    conn.execute("DROP TABLE temp._scan_seen_file_ids")


def move_file_path(conn: sqlite3.Connection, old: str, new: str) -> int:
    """The file is now at `new`: drop any row already there and rename `old`. Returns 1 if `old` was indexed."""
    conn.execute("DELETE FROM main.files WHERE path = ? AND path != ?", (new, old))
    return conn.execute("UPDATE main.files SET path = ? WHERE path = ?", (new, old)).rowcount


def forget_file(conn: sqlite3.Connection, path: str) -> int:
    return conn.execute("DELETE FROM main.files WHERE path = ?", (path,)).rowcount


def keep_no_face(conn: sqlite3.Connection, path: str, when: float) -> None:
    conn.execute("INSERT OR REPLACE INTO main.no_face_kept (path, kept_at) VALUES (?, ?)", (path, when))


def record_arrivals(conn: sqlite3.Connection, rels: list[str], when: float) -> None:
    conn.executemany("INSERT OR REPLACE INTO main.watch_arrivals (path, arrived_at) VALUES (?, ?)",
                     [(r, when) for r in rels])


def delete_files(conn: sqlite3.Connection, file_ids: list[int]) -> None:
    conn.executemany("DELETE FROM main.files WHERE id = ?", [(fid,) for fid in file_ids])
