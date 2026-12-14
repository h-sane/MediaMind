"""Writes to the shared store's unknown-face pool and example cache (watched-folder arrivals).

Callers keep the transaction: nothing here commits. Statements name `main.<table>`."""
from __future__ import annotations

import sqlite3


def add_unknown_faces(gp: sqlite3.Connection, rows: list[tuple]) -> None:
    """rows: (library_id, face_id, provider_id, file_key, embedding, created_at)."""
    gp.executemany(
        "INSERT OR IGNORE INTO main.unknown_faces (library_id, face_id, provider_id, file_key, embedding, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)", rows)


def delete_unknown_faces(gp: sqlite3.Connection, library_id: str, face_ids: list[int]) -> None:
    gp.executemany("DELETE FROM main.unknown_faces WHERE library_id = ? AND face_id = ?",
                   [(library_id, fid) for fid in face_ids])


def delete_library_unknown_faces(gp: sqlite3.Connection, library_id: str) -> None:
    gp.execute("DELETE FROM main.unknown_faces WHERE library_id = ?", (library_id,))


def new_unknown_group(gp: sqlite3.Connection, when: float, state: str | None = None) -> int:
    if state is None:
        return gp.execute("INSERT INTO main.unknown_groups (created_at) VALUES (?)", (when,)).lastrowid
    return gp.execute("INSERT INTO main.unknown_groups (created_at, state) VALUES (?, ?)", (when, state)).lastrowid


def put_unknown_faces_in_group(gp: sqlite3.Connection, group_id: int, rowids: list[int]) -> None:
    gp.executemany("UPDATE main.unknown_faces SET group_id = ? WHERE rowid = ?", [(group_id, r) for r in rowids])


def close_unknown_group(gp: sqlite3.Connection, group_id: int, state: str) -> None:
    gp.execute("UPDATE main.unknown_groups SET state = ? WHERE id = ?", (state, group_id))
    gp.execute("DELETE FROM main.unknown_faces WHERE group_id = ?", (group_id,))


def merge_unknown_groups(gp: sqlite3.Connection, keep_id: int, other_id: int) -> None:
    """Every face of `other_id` joins `keep_id`; the other group closes as 'merged'."""
    gp.execute("UPDATE main.unknown_faces SET group_id = ? WHERE group_id = ?", (keep_id, other_id))
    gp.execute("UPDATE main.unknown_groups SET state = 'merged' WHERE id = ?", (other_id,))
    # Faces taken out of the other group ("Not this one") are not this person either.
    gp.execute("UPDATE main.unknown_groups SET state = ? WHERE state = ?",
               (f"dropped-from:{keep_id}", f"dropped-from:{other_id}"))


def keep_unknown_groups_apart(gp: sqlite3.Connection, a: int, b: int) -> None:
    gp.execute("INSERT OR IGNORE INTO main.unknown_groups_apart (a, b) VALUES (?, ?)", (min(a, b), max(a, b)))


def replace_example_cache(gp: sqlite3.Connection, library_id: str, rows: list[tuple]) -> None:
    """rows: (library_id, provider_id, name_key, name, embedding)."""
    gp.execute("DELETE FROM main.example_cache WHERE library_id = ?", (library_id,))
    gp.executemany("INSERT INTO main.example_cache (library_id, provider_id, name_key, name, embedding)"
                   " VALUES (?, ?, ?, ?, ?)", rows)
