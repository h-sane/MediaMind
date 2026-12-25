"""What was known of a face before the user answered, so that one answer can be taken back exactly."""

from __future__ import annotations

import sqlite3

from mediamind.store import face_writes
from mediamind.store.rejected_matches import same_face

_ANSWERS = ("face_assignments", "rejected_matches")


def _box(r) -> tuple:
    return r["bbox_x1"], r["bbox_y1"], r["bbox_x2"], r["bbox_y2"]


def _about(conn: sqlite3.Connection, table: str, face) -> list[dict]:
    rows = conn.execute(f"SELECT * FROM main.{table} WHERE content_hash = ? AND provider_id = ?",
                        (face["content_hash"], face["provider_id"]))
    return [dict(r) for r in rows if same_face(_box(r), r["frame_no"], _box(face), face["frame_no"])]


def remember(conn: sqlite3.Connection, faces) -> list[dict]:
    """`faces`: rows of faces with their file's content hash. An answer is kept by content, so what
    every copy of the file says goes along."""
    out = []
    for face in faces:
        copies = [r for r in conn.execute(
            """SELECT f.id, f.file_id, f.person_id, f.frame_no, f.bbox_x1, f.bbox_y1, f.bbox_x2, f.bbox_y2
               FROM main.faces f JOIN main.files fi ON fi.id = f.file_id WHERE fi.content_hash = ? AND f.provider_id = ?""",
            (face["content_hash"], face["provider_id"]))
            if same_face(_box(r), r["frame_no"], _box(face), face["frame_no"])] or [face]
        out.append({"face": {k: face[k] for k in face.keys() if k != "embedding"},
                    "copies": [(r["id"], r["file_id"], r["person_id"]) for r in copies],
                    "answers": {table: _about(conn, table, face) for table in _ANSWERS}})
    return out


def put_back(conn: sqlite3.Connection, saved: list[dict]) -> None:
    """The caller commits. Raises sqlite3.IntegrityError when somebody it names no longer exists."""
    for s in saved:
        for table, rows in s["answers"].items():
            conn.executemany(f"DELETE FROM main.{table} WHERE id = ?", [(r["id"],) for r in _about(conn, table, s["face"])])
            for r in rows:
                columns = [c for c in r if c != "id"]
                conn.execute(f"INSERT INTO main.{table} ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
                             [r[c] for c in columns])
        for face_id, _, person_id in s["copies"]:
            face_writes.set_face_person(conn, face_id, person_id)
