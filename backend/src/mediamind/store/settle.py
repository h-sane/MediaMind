"""What the migration would not decide for the user, and how an answer is applied to the one index.

Every function takes a plain connection to `index.sqlite3` (`open_index`), not a folder's view:
a person and a face are the same ones in every folder that holds them.
"""

from __future__ import annotations

import json
import sqlite3
import time
from itertools import combinations

from mediamind.store.migrate_index import _BOX, _same_face
from mediamind.store.persons import dismiss_merge_suggestion, merge_persons
from mediamind.store.unified_views import open_index

# What each kind can be answered with, besides a person's number. Every kind can be dismissed.
ANSWERS = {"split_name": ("same", "different"), "two_names": ("none",), "face_named_two_ways": ("none",),
           "name_against_no": ("none",)}


def _shown_in(conn: sqlite3.Connection, face_id: int) -> dict | None:
    """The face as a picture can be asked for: a folder that holds its file, and its number."""
    file = conn.execute("SELECT files.volume_id, files.path_key FROM faces JOIN files ON files.id = faces.file_id "
                        "WHERE faces.id = ?", (face_id,)).fetchone()
    for folder in conn.execute("SELECT id, path FROM folders WHERE volume_id = ?", (file["volume_id"],)):
        if not folder["path"] or file["path_key"].startswith(folder["path"].casefold() + "/"):
            return {"library_id": folder["id"], "face_id": face_id}
    return None


def items(conn: sqlite3.Connection) -> list[dict]:
    out = []
    for row in conn.execute("SELECT * FROM migration_conflicts ORDER BY id").fetchall():
        data = json.loads(row["data"])
        people = []
        for i in data.get("persons", []):
            for r in conn.execute("SELECT id, COALESCE(name, auto_label) AS name FROM persons WHERE id = ?", (i,)):
                best = conn.execute("SELECT id FROM faces WHERE person_id = ? ORDER BY confidence DESC, id LIMIT 1",
                                    (i,)).fetchone()
                people.append(dict(r) | {"picture": best and _shown_in(conn, best["id"])})
        face, files, picture = data.get("face"), [], None
        if face:
            files = [r["path"] for r in conn.execute("SELECT path FROM files WHERE content_hash = ?",
                                                     (face["content_hash"],))]
            for f in conn.execute("SELECT faces.* FROM faces JOIN files ON files.id = faces.file_id "
                                  "WHERE content_hash = ? AND provider_id = ?",
                                  (face["content_hash"], face["provider_id"])).fetchall():
                if _same_face(f, face):
                    picture = _shown_in(conn, f["id"])
                    break
        out.append({"id": row["id"], "kind": row["kind"], "detail": row["detail"], "persons": people,
                    "face": face, "files": files, "picture": picture,
                    "answers": list(ANSWERS.get(row["kind"], ()))})
    return out


def answer(conn: sqlite3.Connection, item_id: int, choice: str) -> None:
    """`choice` is "dismiss", one of the kind's words, or the number of the person the face is."""
    item = next((i for i in items(conn) if i["id"] == item_id), None)
    if item is None:
        raise ValueError(f"nothing to settle with number {item_id}")
    people = [p["id"] for p in item["persons"]]
    picked = int(choice) if choice.isdigit() else None
    if choice == "dismiss":
        pass
    elif item["kind"] == "split_name" and choice == "same":
        for other in people[1:]:
            _merge(conn, other, people[0])
    elif item["kind"] == "split_name" and choice == "different":
        for a, b in combinations(people, 2):
            dismiss_merge_suggestion(conn, a, b)
    elif item["face"] and (choice == "none" or picked in people):
        _name_face(conn, item["face"], picked, people)
    else:
        raise ValueError(f"{item['kind']} cannot be answered with {choice!r}")
    conn.execute("DELETE FROM migration_conflicts WHERE id = ?", (item_id,))
    conn.commit()


def _merge(conn: sqlite3.Connection, source: int, target: int) -> None:
    for table in ("global_person_links",):
        conn.execute(f"UPDATE OR IGNORE {table} SET local_person_id = ? WHERE local_person_id = ?", (target, source))
        conn.execute(f"DELETE FROM {table} WHERE local_person_id = ?", (source,))
    conn.execute("INSERT OR IGNORE INTO person_folders SELECT ?, folder_id, membership, primary_folder_path "
                 "FROM person_folders WHERE person_id = ?", (target, source))
    if not merge_persons(conn, source, target):
        raise ValueError("those two cannot be merged")


def _name_face(conn: sqlite3.Connection, face: dict, person: int | None, asked: list[int]) -> None:
    """The face is `person`; with None it is none of `asked`. Either way it is written down, so
    a sort does not undo it."""
    content, provider = face["content_hash"], face["provider_id"]

    def mine(sql: str) -> list[sqlite3.Row]:
        return [r for r in conn.execute(sql, (content, provider)).fetchall() if _same_face(r, face)]

    for table in ("face_assignments", "rejected_matches"):
        for row in mine(f"SELECT * FROM {table} WHERE content_hash = ? AND provider_id = ?"):
            if table == "face_assignments" or row["person_id"] == person:
                conn.execute(f"DELETE FROM {table} WHERE id = ?", (row["id"],))
    values = (content, provider, *(face[c] for c in _BOX), face["frame_no"])

    def record(table: str, who: int, **extra) -> None:
        columns = ("content_hash", "provider_id", *_BOX, "frame_no", "person_id", "created_at", *extra)
        conn.execute(f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
                     (*values, who, time.time(), *extra.values()))

    if person is None:
        for who in asked:
            record("rejected_matches", who)
    else:
        record("face_assignments", person, source="user")
    for row in mine("SELECT faces.* FROM faces JOIN files ON files.id = faces.file_id "
                    "WHERE content_hash = ? AND provider_id = ?"):
        conn.execute("UPDATE faces SET person_id = ? WHERE id = ?", (person, row["id"]))
