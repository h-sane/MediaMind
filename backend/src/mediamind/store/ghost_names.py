"""Names with nobody behind them: every face that carried the name is gone, but the name stayed.

A name is created by naming a face, and nothing removed it when its last face went (a deleted
file, a rescan that regrouped the faces). Only the one index can tell: a name with no faces in
one folder may have plenty in another.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections import defaultdict
from dataclasses import dataclass

from mediamind.store import parked_files

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Ghost:
    name: str
    person_ids: tuple[int, ...]
    global_ids: tuple[int, ...]


def _key(name: str) -> str:
    return " ".join(name.split()).casefold()


def find(conn: sqlite3.Connection, *, keep_answered: bool = True) -> list[Ghost]:
    """Names with no face anywhere, no folder of their own and no file tagged with them.

    With `keep_answered` (what runs by itself) a name is also kept while anything could bring
    its face back: an answer the user gave, or any saved assignment to a file the index still
    has (a rescan takes a file's faces away and puts them back). Without it the user has looked
    at the list and asked for it to go."""
    persons: dict[str, list[int]] = defaultdict(list)
    globals_: dict[str, list[int]] = defaultdict(list)
    shown: dict[str, str] = {}
    housed: set[str] = set()
    parked = parked_files.hashes()  # files of ignored folders: their people come back with them
    parked_people = parked_files.tagged()
    for pid, name in conn.execute("SELECT id, name FROM main.persons WHERE name IS NOT NULL"):
        if _key(name):
            persons[_key(name)].append(pid)
            shown.setdefault(_key(name), " ".join(name.split()))
    for gid, name, folder in conn.execute("SELECT id, name, primary_location FROM main.global_persons"):
        if name and _key(name):
            globals_[_key(name)].append(gid)
            shown.setdefault(_key(name), " ".join(name.split()))
            if folder:
                housed.add(_key(name))

    def any_row(sql: str, ids: list[int]) -> bool:
        return conn.execute(sql, (json.dumps(ids),)).fetchone() is not None

    mine = "person_id IN (SELECT value FROM json_each(?))"
    out = []
    for key, name in shown.items():
        ids = persons.get(key, [])
        if key in housed:
            continue
        if any_row(f"SELECT 1 FROM main.faces WHERE {mine}", ids):
            continue
        if any_row(f"SELECT 1 FROM main.manual_tags WHERE {mine}", ids):
            continue
        if any_row(f"SELECT 1 FROM main.person_folders WHERE {mine} AND primary_folder_path IS NOT NULL", ids):
            continue
        if keep_answered and any_row(
                f"SELECT 1 FROM main.face_assignments a WHERE a.{mine} AND (a.source = 'user'"
                " OR EXISTS (SELECT 1 FROM main.files fi WHERE fi.content_hash = a.content_hash))", ids):
            continue
        if parked and any(r[0] in parked for r in conn.execute(
                f"SELECT content_hash FROM main.face_assignments WHERE {mine}", (json.dumps(ids),))):
            continue
        if parked_people.intersection(ids):
            continue
        out.append(Ghost(name, tuple(ids), tuple(globals_.get(key, []))))
    return sorted(out, key=lambda g: g.name.casefold())


def remove(conn: sqlite3.Connection, *, keep_answered: bool = True) -> list[str]:
    """Delete those names (their rows only; no file is touched). Returns the names removed.
    Looked up again under the write lock, so a name given a face meanwhile stays."""
    conn.execute("PRAGMA foreign_keys = ON")
    if not conn.execute("PRAGMA foreign_keys").fetchone()[0]:
        raise RuntimeError("foreign keys are off: the names' answers would be left behind")
    conn.execute("BEGIN IMMEDIATE")
    try:
        found = find(conn, keep_answered=keep_answered)
        for g in found:
            conn.executemany("DELETE FROM main.persons WHERE id = ?", [(i,) for i in g.person_ids])
            conn.executemany("DELETE FROM main.global_persons WHERE id = ?", [(i,) for i in g.global_ids])
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    if found:
        logger.info("removed %d name(s) that no face carries any more", len(found))
    return [g.name for g in found]
