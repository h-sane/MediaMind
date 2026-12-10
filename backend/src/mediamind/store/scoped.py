"""What differs when a write goes to the app-wide index instead of a folder's own.

`conn.folder_id` is set only on a connection into the app-wide index. Everything else that makes a
write stay inside its folder is a subquery on the unqualified table name, which there is the
folder's TEMP view and in a folder index is the table itself.
"""

from __future__ import annotations

import sqlite3


def folder_of(conn: sqlite3.Connection) -> str | None:
    return getattr(conn, "folder_id", None)


def insert(conn: sqlite3.Connection, table: str, row: dict, verb: str = "INSERT", tail: str = "") -> sqlite3.Cursor:
    """Insert into a table that carries a folder_id in the app-wide index."""
    if folder_of(conn):
        row = row | {"folder_id": conn.folder_id}
    return conn.execute(
        f"{verb} INTO main.{table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))}) {tail}",
        tuple(row.values()))


def conflict(conn: sqlite3.Connection, columns: str) -> str:
    """An UPSERT's conflict target: uniqueness is per folder in the app-wide index."""
    return f"folder_id, {columns}" if folder_of(conn) else columns


def here(conn: sqlite3.Connection) -> tuple[str, tuple]:
    """For a table with no id to scope by: the extra WHERE term and its parameter."""
    return (" AND folder_id = ?", (conn.folder_id,)) if folder_of(conn) else ("", ())


def place(conn: sqlite3.Connection, rel: str) -> dict:
    """How files, manual_tags and no_face_kept name a file in this folder."""
    if not folder_of(conn):
        return {"path": rel}
    path = f"{conn.folder_path}/{rel}" if conn.folder_path else rel
    return {"volume_id": conn.volume_id, "path": path, "path_key": path.casefold()}
