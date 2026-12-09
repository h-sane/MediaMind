"""Writes the arrivals, Suggestions and auto-filing code make to the shared people store.

Callers keep the transaction: nothing here commits. Statements name `main.<table>`."""
from __future__ import annotations

import sqlite3


def add_arrival_copy(gp: sqlite3.Connection, kind: str, library_id: str, path: str, content_hash: str, size: int,
                     other_path: str, other_library_id: str | None, other_folder: str, when: float) -> int:
    return gp.execute(
        "INSERT INTO main.arrival_copies (kind, library_id, path, content_hash, size, other_path, other_library_id,"
        " other_folder, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (kind, library_id, path, content_hash, size, other_path, other_library_id, other_folder, when)).lastrowid


def resolve_arrival_copy(gp: sqlite3.Connection, copy_id: int, how: str) -> None:
    gp.execute("UPDATE main.arrival_copies SET resolved = ? WHERE id = ?", (how, copy_id))


def dismiss_filed(gp: sqlite3.Connection, move_id: int) -> None:
    gp.execute("INSERT OR IGNORE INTO main.inbox_dismissed (move_id) VALUES (?)", (move_id,))


def decline_filing_of(gp: sqlite3.Connection, paths: list[str]) -> None:
    """Never auto-file again the pictures last seen at these paths (matched by content through fingerprints)."""
    gp.executemany("INSERT OR IGNORE INTO main.filing_declined (content_hash) "
                   "SELECT content_hash FROM main.fingerprints WHERE path = ?", [(p,) for p in paths])


def settle_groups(gp: sqlite3.Connection, hashes: list[str], when: float) -> None:
    gp.executemany("INSERT OR IGNORE INTO main.group_settled (content_hash, created_at) VALUES (?, ?)",
                   [(h, when) for h in hashes])


def upsert_group_rule(gp: sqlite3.Connection, key: str, names: str, dest: str | None, when: float) -> None:
    gp.execute(
        "INSERT INTO main.group_rules (key, names, dest, created_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET dest = excluded.dest, names = excluded.names", (key, names, dest, when))


def set_auto_file(gp: sqlite3.Connection, library_id: str, on: bool) -> None:
    if on:
        gp.execute("INSERT OR IGNORE INTO main.auto_file_libraries (library_id) VALUES (?)", (library_id,))
    else:
        gp.execute("DELETE FROM main.auto_file_libraries WHERE library_id = ?", (library_id,))


def dismiss_home_prompt(gp: sqlite3.Connection, key: str, when: float) -> None:
    gp.execute("INSERT OR IGNORE INTO main.home_prompt_dismissed (name_key, created_at) VALUES (?, ?)", (key, when))
