"""Files a scan could not process, and the hand labels the user gives them.

A file that times out or cannot be decoded is never dropped silently: it is kept
here with the reason, shown to the user in the folder view, and can be tagged to a
person by hand. Everything keys on the library-relative path because a file that
never finished hashing has no `files` row.
"""

from __future__ import annotations

from mediamind.store import scoped
import sqlite3
import time
from dataclasses import dataclass


# Plain-language reasons shown to the user next to a file that was not scanned.
REASONS = {
    "read_timeout": "The drive did not deliver this file in time.",
    "decode_timeout": "Opening this video and sampling frames took too long.",
    "read_error": "This file could not be read.",
    "decode_failed": "This file could not be decoded as an image or video.",
    "incomplete": "Only part of this file is here: its download or copy never finished.",
    "empty": "This file is empty.",
    "interrupted": "The scan was interrupted before this file's faces were saved.",
}
NO_POINT = ("incomplete", "empty")  # trying again changes nothing until the file itself changes
TRIES = 3  # what is tried again by itself, before it is left to the user


@dataclass(frozen=True)
class Unprocessed:
    path: str
    kind: str
    size: int
    reason: str
    message: str
    attempts: int
    failed_at: float
    person_ids: list[int]


def replace_unprocessed(
    conn: sqlite3.Connection,
    failures: list[tuple[str, str, int, str, str]],
    scan_id: str,
) -> None:
    """Make the table match this scan's outcome. `failures` is
    (rel_path, kind, size, reason, message). A file that failed before keeps
    counting its attempts; a file that succeeded this time disappears from the list
    (its hand labels stay in `manual_tags`)."""
    previous = {r["path"]: r["attempts"] for r in conn.execute("SELECT path, attempts FROM unprocessed_files")}
    now = time.time()
    conn.execute("DELETE FROM main.unprocessed_files WHERE path IN (SELECT path FROM unprocessed_files)"
                 f"{scoped.here(conn)[0]}", scoped.here(conn)[1])
    for p, k, sz, reason, msg in failures:
        scoped.insert(conn, "unprocessed_files", {
            "path": p, "kind": k, "size": sz, "reason": reason, "message": msg,
            "attempts": previous.get(p, 0) + 1, "last_scan_id": scan_id, "failed_at": now})
    conn.commit()


def note_unprocessed(conn: sqlite3.Connection, path: str, kind: str, size: int, reason: str) -> None:
    """One file that could not be scanned now; an earlier note about it counts as one attempt more."""
    row = conn.execute("SELECT attempts FROM unprocessed_files WHERE path = ?", (path,)).fetchone()
    _drop(conn, path)
    scoped.insert(conn, "unprocessed_files", {
        "path": path, "kind": kind, "size": size, "reason": reason, "message": REASONS[reason],
        "attempts": (row["attempts"] if row else 0) + 1, "last_scan_id": "", "failed_at": time.time()})
    conn.commit()


def forget_unprocessed(conn: sqlite3.Connection, path: str) -> None:
    """It was scanned after all."""
    if conn.execute("SELECT 1 FROM unprocessed_files WHERE path = ?", (path,)).fetchone():
        _drop(conn, path)
        conn.commit()


def _drop(conn: sqlite3.Connection, path: str) -> None:
    where, args = scoped.here(conn)
    conn.execute(f"DELETE FROM main.unprocessed_files WHERE path = ?{where}", (path, *args))


def list_unprocessed(conn: sqlite3.Connection, under: str | None = None) -> list[Unprocessed]:
    """Unprocessed files, optionally only those inside a library-relative folder."""
    sql = "SELECT path, kind, size, reason, message, attempts, failed_at FROM unprocessed_files"
    args: tuple = ()
    if under:
        sql += " WHERE path LIKE ?"
        args = (under.strip("/") + "/%",)
    rows = conn.execute(sql + " ORDER BY path", args).fetchall()
    tags: dict[str, list[int]] = {}
    for t in conn.execute("SELECT path, person_id FROM manual_tags ORDER BY tagged_at"):
        tags.setdefault(t["path"], []).append(t["person_id"])
    return [
        Unprocessed(r["path"], r["kind"], r["size"], r["reason"], r["message"], r["attempts"], r["failed_at"], tags.get(r["path"], []))
        for r in rows
    ]


def tag_file(conn: sqlite3.Connection, path: str, person_id: int) -> bool:
    """Label a file with a person by hand. False if the person does not exist."""
    return tag_files(conn, [path], person_id)


def tag_files(conn: sqlite3.Connection, paths: list[str], person_id: int) -> bool:
    """`tag_file` for many files: the person is looked up once (that reads the whole folder's
    people) and all are saved together."""
    if conn.execute("SELECT 1 FROM persons WHERE id = ?", (person_id,)).fetchone() is None:
        return False
    for path in paths:
        row = scoped.place(conn, path) | {"person_id": person_id, "tagged_at": time.time()}
        conn.execute(f"INSERT OR REPLACE INTO main.manual_tags ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                     tuple(row.values()))
    conn.commit()
    return True


def untag_file(conn: sqlite3.Connection, path: str, person_id: int) -> None:
    row = scoped.place(conn, path)
    row.pop("path") if "path_key" in row else None  # there the key, not the spelling, names the file
    conn.execute(f"DELETE FROM main.manual_tags WHERE {' AND '.join(f'{c} = ?' for c in row)} AND person_id = ?",
                 (*row.values(), person_id))
    conn.commit()


def manual_tagged_paths(conn: sqlite3.Connection, person_id: int) -> list[tuple[str, str, int | None]]:
    """(path, kind, file_id) for every file hand-labelled with this person."""
    return [
        (r["path"], r["kind"] or "image", r["file_id"])
        for r in conn.execute(
            """
            SELECT t.path AS path,
                   COALESCE(f.kind, u.kind) AS kind,
                   f.id AS file_id
            FROM manual_tags t
            LEFT JOIN files f ON f.path = t.path
            LEFT JOIN unprocessed_files u ON u.path = t.path
            WHERE t.person_id = ?
            ORDER BY t.path
            """,
            (person_id,),
        )
    ]
