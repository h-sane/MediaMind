"""Every write the face scan, teaching and re-indexing make to a folder's index, in one place.

Callers keep the transaction: nothing here commits. Each statement names `main.<table>` so it is
clear which database it writes to once the app holds more than one."""
from __future__ import annotations

import json
import sqlite3

from mediamind.store import scoped
from mediamind.store.file_lookup import at_paths


def add_person(conn: sqlite3.Connection, auto_label: str, name: str | None, provider_id: str) -> int:
    person_id = conn.execute(
        "INSERT INTO main.persons (auto_label, name, provider_id) VALUES (?, ?, ?)",
        (auto_label, name, provider_id)).lastrowid
    if scoped.folder_of(conn):  # a new person with no face yet still belongs to this folder
        conn.execute("INSERT INTO main.person_folders (person_id, folder_id) VALUES (?, ?)",
                     (person_id, conn.folder_id))
    return person_id


def person_named(conn: sqlite3.Connection, provider_id: str, key: str, but: int | None = None) -> int | None:
    """The person with this name (`teach.name_key` form) anywhere in the index, made a person of
    this folder too. One name is one person, wherever they were first seen."""
    from mediamind.core.faces.teach import name_key

    for r in conn.execute("SELECT id, name FROM main.persons WHERE name IS NOT NULL AND provider_id = ? ORDER BY id",
                          (provider_id,)).fetchall():
        if r["id"] != but and name_key(r["name"]) == key:
            if scoped.folder_of(conn):
                conn.execute("INSERT OR IGNORE INTO main.person_folders (person_id, folder_id) VALUES (?, ?)",
                             (r["id"], conn.folder_id))
            return r["id"]
    return None


def set_person_fact(conn: sqlite3.Connection, person_id: int, column: str, value: str | None) -> int:
    """`membership` and `primary_folder_path`: in the app-wide index these are facts about a person
    in one folder. Returns 0 for a person this folder does not have."""
    if not scoped.folder_of(conn):
        return conn.execute(f"UPDATE main.persons SET {column} = ? WHERE id = ?", (value, person_id)).rowcount
    if conn.execute("SELECT 1 FROM persons WHERE id = ?", (person_id,)).fetchone() is None:
        return 0
    return conn.execute(
        f"INSERT INTO main.person_folders (person_id, folder_id, {column}) VALUES (?, ?, ?) "
        f"ON CONFLICT(person_id, folder_id) DO UPDATE SET {column} = excluded.{column}",
        (person_id, conn.folder_id, value)).rowcount


def set_person_membership(conn: sqlite3.Connection, person_id: int, membership: str) -> int:
    return set_person_fact(conn, person_id, "membership", membership)


def delete_person(conn: sqlite3.Connection, person_id: int) -> None:
    """Take the person out of this folder; gone altogether only when no folder and no face holds them."""
    if not scoped.folder_of(conn):
        conn.execute("DELETE FROM main.persons WHERE id = ?", (person_id,))
        return
    conn.execute("DELETE FROM main.person_folders WHERE person_id = ? AND folder_id = ?", (person_id, conn.folder_id))
    conn.execute(
        "DELETE FROM main.persons WHERE id = ?1 AND NOT EXISTS (SELECT 1 FROM main.person_folders WHERE person_id = ?1)"
        " AND NOT EXISTS (SELECT 1 FROM main.faces WHERE person_id = ?1)", (person_id,))


def merge_person_folders(conn: sqlite3.Connection, source_id: int, target_id: int) -> None:
    """Before `source` is deleted by a merge: every folder that had them now has `target`."""
    # The one index keeps a person's folders in a table of its own; a folder index has no such thing.
    if conn.execute("SELECT 1 FROM main.sqlite_master WHERE name = 'person_folders'").fetchone():
        conn.execute(
            "INSERT OR IGNORE INTO main.person_folders (person_id, folder_id, membership, primary_folder_path)"
            " SELECT ?, folder_id, membership, primary_folder_path FROM main.person_folders WHERE person_id = ?",
            (target_id, source_id))


def repoint_person_records(conn: sqlite3.Connection, source_id: int, target_id: int) -> None:
    """Before `source` is deleted by a merge: its Nos, tags and choices become `target`'s.
    Deleting the person would drop them (or leave them pointing at nobody). A row `target`
    already has is left to the delete."""
    for table in ("rejected_matches", "rejected_person_files", "manual_tags", "pending_matches",
                  "route_choices", "folder_binding_members"):
        conn.execute(f"UPDATE OR IGNORE main.{table} SET person_id = ? WHERE person_id = ?", (target_id, source_id))
    conn.execute("DELETE FROM main.manual_tags WHERE person_id = ?", (source_id,))  # no foreign key in a folder index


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
                      decision: str | None = None) -> bool:
    """False when nothing was asked: "is this Person_123?" is no question (only a named person
    can be asked about), and neither is one about a person removed since the matching read them."""
    if decision is None:
        person = conn.execute("SELECT name FROM main.persons WHERE id = ?", (person_id,)).fetchone()
        if person is None or not person[0]:
            return False
    scoped.insert(conn, "pending_matches",
                  {"face_id": face_id, "person_id": person_id, "confidence": confidence, "decision": decision})
    return True


def drop_open_questions_on_face(conn: sqlite3.Connection, face_id: int, answered_person_id: int) -> None:
    """Forget the face's unanswered "is this X?" questions, and any about the person it was just given."""
    conn.execute("DELETE FROM main.pending_matches WHERE face_id = ? AND (decision IS NULL OR person_id = ?)",
                 (face_id, answered_person_id))


def open_questions(conn: sqlite3.Connection, provider_id: str, file_ids: set[int] | None = None) -> list[sqlite3.Row]:
    """This folder's unanswered questions about the provider's faces; only those in `file_ids` when given."""
    only = " AND f.file_id IN (SELECT value FROM json_each(?))" if file_ids is not None else ""
    return conn.execute(
        "SELECT q.id, q.face_id, q.person_id, q.confidence FROM pending_matches q JOIN main.faces f ON f.id = q.face_id"
        f" WHERE q.decision IS NULL AND f.provider_id = ?{only} ORDER BY q.id",
        (provider_id, *([json.dumps(sorted(file_ids))] if file_ids is not None else ()))).fetchall()


def drop_questions(conn: sqlite3.Connection, question_ids: list[int]) -> None:
    """Forget these questions, but none that was answered since they were read."""
    conn.executemany("DELETE FROM main.pending_matches WHERE id = ? AND decision IS NULL", [(q,) for q in question_ids])


def set_question_scores(conn: sqlite3.Connection, scores: list[tuple[float, int]]) -> None:
    conn.executemany("UPDATE main.pending_matches SET confidence = ? WHERE id = ? AND decision IS NULL", scores)


def is_asked(conn: sqlite3.Connection, face_id: int, person_id: int) -> bool:
    return conn.execute("SELECT 1 FROM main.pending_matches WHERE face_id = ? AND person_id = ? AND decision IS NULL",
                        (face_id, person_id)).fetchone() is not None


def drop_open_questions_about(conn: sqlite3.Connection, person_ids: list[int]) -> None:
    """Forget every unanswered question about these people, in every folder."""
    conn.execute(f"DELETE FROM main.pending_matches WHERE decision IS NULL AND person_id IN ({','.join('?' * len(person_ids))})",
                 person_ids)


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
    names = ("provider_id", "vector", "dim", "frame_no", "bbox_x1", "bbox_y1", "bbox_x2", "bbox_y2")
    for r in rows:
        scoped.insert(conn, "embeddings", {"content_hash": content_hash} | dict(zip(names, r)))


def prune_unseen(conn: sqlite3.Connection, provider_id: str, seen_file_ids: set[int]) -> None:
    """After a full walk: drop this provider's faces on files the walk did not reach, then the file
    rows that are unseen and hold no face of any provider. Goes through a temp table because
    `NOT IN (?, ?, ...)` passes SQLite's bound-parameter limit on large folders."""
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS _scan_seen_file_ids (file_id INTEGER PRIMARY KEY)")
    conn.execute("DELETE FROM temp._scan_seen_file_ids")
    conn.executemany("INSERT INTO temp._scan_seen_file_ids (file_id) VALUES (?)", [(f,) for f in seen_file_ids])
    conn.execute(
        "DELETE FROM main.faces WHERE provider_id = ? AND file_id NOT IN (SELECT file_id FROM temp._scan_seen_file_ids)"
        " AND file_id IN (SELECT id FROM files)",
        (provider_id,))
    conn.execute(
        "DELETE FROM main.files WHERE id NOT IN (SELECT file_id FROM temp._scan_seen_file_ids)"
        " AND id NOT IN (SELECT DISTINCT file_id FROM main.faces) AND id IN (SELECT id FROM files)")
    conn.execute("DROP TABLE temp._scan_seen_file_ids")


def move_file_path(conn: sqlite3.Connection, old: str, new: str) -> int:
    """The file is now at `new`: drop any row already there and rename `old`. Returns 1 if `old` was indexed."""
    row = scoped.place(conn, new)
    there, at_new = at_paths(conn, [new])
    conn.execute(f"DELETE FROM main.files WHERE {there} AND path != ?", (*at_new, scoped.place(conn, old)["path"]))
    here, at_old = at_paths(conn, [old])
    return conn.execute(f"UPDATE main.files SET {', '.join(f'{c} = ?' for c in row)} WHERE {here}",
                        (*row.values(), *at_old)).rowcount


def relocate_file(conn: sqlite3.Connection, old: str, to: sqlite3.Connection, new: str) -> int:
    """App-wide index: a file moved to another folder is the same record at a new place. Its faces,
    and the people on them, are not touched. `conn` and `to` are the two folders' views."""
    was, now = scoped.place(conn, old), scoped.place(to, new)
    here = (was["volume_id"], was["path_key"])
    there = (now["volume_id"], now["path_key"])
    if here != there:
        conn.execute("DELETE FROM main.files WHERE volume_id = ? AND path_key = ?", there)
    moved = 0
    for table in ("files", "manual_tags", "no_face_kept"):
        count = conn.execute(f"UPDATE OR REPLACE main.{table} SET volume_id = ?, path = ?, path_key = ? "
                             "WHERE volume_id = ? AND path_key = ?", (now["volume_id"], now["path"], now["path_key"], *here)).rowcount
        moved = moved or (count if table == "files" else 0)
    conn.execute("UPDATE OR REPLACE main.video_signatures SET folder_id = ?, path = ? WHERE folder_id = ? AND path = ?",
                 (to.folder_id, new, conn.folder_id, old))
    return moved


def forget_file(conn: sqlite3.Connection, path: str) -> int:
    here, values = at_paths(conn, [path])
    return conn.execute(f"DELETE FROM main.files WHERE {here}", values).rowcount


def keep_no_face(conn: sqlite3.Connection, path: str, when: float) -> None:
    row = scoped.place(conn, path) | {"kept_at": when}
    conn.execute(f"INSERT OR REPLACE INTO main.no_face_kept ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                 tuple(row.values()))


def record_arrivals(conn: sqlite3.Connection, rels: list[str], when: float) -> None:
    for rel in rels:
        scoped.insert(conn, "watch_arrivals", {"path": rel, "arrived_at": when}, verb="INSERT OR REPLACE")


def delete_files(conn: sqlite3.Connection, file_ids: list[int]) -> None:
    conn.executemany("DELETE FROM main.files WHERE id = ?", [(fid,) for fid in file_ids])
