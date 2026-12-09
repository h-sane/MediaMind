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


def replace_example_cache(gp: sqlite3.Connection, library_id: str, rows: list[tuple]) -> None:
    """rows: (library_id, provider_id, name_key, name, embedding)."""
    gp.execute("DELETE FROM main.example_cache WHERE library_id = ?", (library_id,))
    gp.executemany("INSERT INTO main.example_cache (library_id, provider_id, name_key, name, embedding)"
                   " VALUES (?, ?, ?, ?, ?)", rows)
