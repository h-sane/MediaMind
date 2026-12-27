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


def unsettle_groups(gp: sqlite3.Connection, hashes: list[str]) -> None:
    """Group pictures to be asked about again: the answer they had no longer stands."""
    gp.executemany("DELETE FROM main.group_settled WHERE content_hash = ?", [(h,) for h in hashes])


def drop_group_rules(gp: sqlite3.Connection, keys: list[str]) -> int:
    n = 0
    for k in keys:
        n += gp.execute("DELETE FROM main.group_rules WHERE key = ?", (k,)).rowcount
    return n


def add_group_folder(gp: sqlite3.Connection, scope: str, path: str) -> None:
    gp.execute("INSERT OR IGNORE INTO main.group_folders (scope, path) VALUES (?, ?)", (scope, path))


def remove_group_folder(gp: sqlite3.Connection, scope: str, path: str) -> None:
    gp.execute("DELETE FROM main.group_folders WHERE scope = ? AND path = ?", (scope, path))


def set_group_pick(gp: sqlite3.Connection, key: str, dest: str | None) -> None:
    if dest is None:
        gp.execute("DELETE FROM main.group_picks WHERE key = ?", (key,))
    else:
        gp.execute("INSERT INTO main.group_picks (key, dest) VALUES (?, ?) "
                   "ON CONFLICT(key) DO UPDATE SET dest = excluded.dest", (key, dest))


def confirm_moves(gp: sqlite3.Connection, pairs: list[tuple[str, str]], when: float) -> None:
    """(content_hash, name key) pairs the user said may move out to that person's folder."""
    gp.executemany("INSERT OR IGNORE INTO main.move_confirmed (content_hash, name_key, created_at) VALUES (?, ?, ?)",
                   [(h, k, when) for h, k in pairs])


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


def rename_in_group_rules(gp: sqlite3.Connection, old_key: str, new_key: str, new_name: str, key_of) -> None:
    """A "pictures of exactly these people go here" rule, or the folder only picked for them, follows
    a name that was merged away. What the new set of people already has stays as it is."""
    for row in gp.execute("SELECT key, dest FROM group_picks").fetchall():
        parts = set(row["key"].split("|"))
        if old_key not in parts:
            continue
        key = "|".join(sorted(parts - {old_key} | {new_key}))
        gp.execute("DELETE FROM main.group_picks WHERE key = ?", (row["key"],))
        if "|" in key:
            gp.execute("INSERT OR IGNORE INTO main.group_picks (key, dest) VALUES (?, ?)", (key, row["dest"]))
    for row in gp.execute("SELECT key, names, dest, created_at FROM group_rules").fetchall():
        parts = set(row["key"].split("|"))
        if old_key not in parts:
            continue
        key = "|".join(sorted(parts - {old_key} | {new_key}))
        names = [n for n in row["names"].split(", ") if key_of(n) not in (old_key, new_key)] + [new_name]
        gp.execute("DELETE FROM main.group_rules WHERE key = ?", (row["key"],))
        if "|" in key:
            gp.execute("INSERT OR IGNORE INTO main.group_rules (key, names, dest, created_at) VALUES (?, ?, ?, ?)",
                       (key, ", ".join(sorted(names, key=str.casefold)), row["dest"], row["created_at"]))


def add_misplaced(gp: sqlite3.Connection, library_id: str, path: str, owner_key: str, owner_name: str,
                  owner_folder: str, names_json: str, when: float) -> None:
    """A new file in `owner_name`'s folder that shows only other people (core/misplaced.py). Replaces
    any waiting row for the same path."""
    gp.execute("DELETE FROM main.misplaced_arrivals WHERE path = ? AND resolved IS NULL", (path,))
    gp.execute(
        "INSERT INTO main.misplaced_arrivals (library_id, path, owner_key, owner_name, owner_folder, names, at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)", (library_id, path, owner_key, owner_name, owner_folder, names_json, when))


def resolve_misplaced(gp: sqlite3.Connection, item_ids: list[int], how: str) -> None:
    gp.executemany("UPDATE main.misplaced_arrivals SET resolved = ? WHERE id = ?", [(how, i) for i in item_ids])
