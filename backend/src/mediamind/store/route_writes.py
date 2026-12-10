"""Writes the organize, binding, undo, multi-person, pending and tidy routes make.

Callers keep the transaction: nothing here commits. Statements name `main.<table>`."""
from __future__ import annotations

from mediamind.store import scoped
import sqlite3


def set_person_for_files(conn: sqlite3.Connection, person_id: int, provider_id: str, file_ids: list[int]) -> None:
    marks = ",".join("?" * len(file_ids))
    conn.execute(f"UPDATE main.faces SET person_id = ? WHERE provider_id = ? AND file_id IN ({marks})",
                 (person_id, provider_id, *file_ids))


def clear_route_choice(conn: sqlite3.Connection, file_id: int) -> None:
    clause, args = scoped.here(conn)
    conn.execute(f"DELETE FROM main.route_choices WHERE file_id = ?{clause}", (file_id, *args))


def set_route_choice(conn: sqlite3.Connection, file_id: int, person_id: int, when: float) -> None:
    scoped.insert(
        conn, "route_choices", {"file_id": file_id, "person_id": person_id, "decided_at": when},
        tail=f"ON CONFLICT({scoped.conflict(conn, 'file_id')}) DO UPDATE SET person_id = excluded.person_id,"
             " decided_at = excluded.decided_at")


def delete_binding(conn: sqlite3.Connection, binding_id: int) -> None:
    conn.execute("DELETE FROM main.folder_bindings WHERE id = ?", (binding_id,))


def set_person_name(conn: sqlite3.Connection, person_id: int, name: str | None) -> None:
    conn.execute("UPDATE main.persons SET name = ? WHERE id = ?", (name, person_id))


def delete_rejected_person_file(conn: sqlite3.Connection, content_hash: str, provider_id: str, person_id: int) -> None:
    conn.execute("DELETE FROM main.rejected_person_files WHERE content_hash = ? AND provider_id = ? AND person_id = ?",
                 (content_hash, provider_id, person_id))


def set_pending_decision(conn: sqlite3.Connection, pending_id: int, decision: str) -> None:
    conn.execute("UPDATE main.pending_matches SET decision = ? WHERE id = ?", (decision, pending_id))


def set_organize_manifest(conn: sqlite3.Connection, rowid: int, path: str) -> None:
    conn.execute("UPDATE main.organize_actions SET manifest_path = ? WHERE rowid = ?", (path, rowid))


def set_global_move_manifest(gp: sqlite3.Connection, rowid: int, path: str) -> None:
    gp.execute("UPDATE main.global_move_actions SET manifest_path = ? WHERE rowid = ?", (path, rowid))
