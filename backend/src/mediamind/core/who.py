"""One person by the name the app remembers them by (people_hub.Person.ref), without a People snapshot:
what an action needs in the engine, which answers no page and may never have made one."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass

from mediamind.core.faces.teach import name_key
from mediamind.store import global_people as gp_store
from mediamind.store.unified_overview import app_wide, folders_holding


@dataclass(frozen=True)
class Who:
    ref: str
    name: str | None
    persons: list[int]  # their numbers in the index
    provider_id: str

    @property
    def key(self) -> str:
        return name_key(self.name or "")


def find(ref: str) -> Who | None:
    """`ref`: "n:" and the name's key, or "p:<folder>:<number>" for somebody not named yet."""
    with closing(app_wide()) as conn, closing(gp_store.open_global_db()) as gp:
        if ref.startswith("n:"):
            rows = [r for r in conn.execute("SELECT id, name, provider_id FROM persons WHERE name IS NOT NULL")
                    if name_key(r["name"]) == name_key(ref[2:])]
        else:
            number = ref.rpartition(":")[2]
            rows = conn.execute("SELECT id, name, provider_id FROM persons WHERE id = ?",
                                (int(number) if number.isdigit() else -1,)).fetchall()
        if not rows:
            return None
        ids = {r["id"] for r in rows}
        links = gp_store.all_links(gp)
        together = {g for g, link in links if link.local_person_id in ids}
        linked = {link.local_person_id for g, link in links if g in together} - ids
        # A link to a number the index no longer has is left out.
        ids |= {r["id"] for r in conn.execute("SELECT id FROM persons WHERE id IN (SELECT value FROM json_each(?))",
                                              (json.dumps(sorted(linked)),))}
        return Who(ref, rows[0]["name"], sorted(ids), rows[0]["provider_id"])


def outermost(conn: sqlite3.Connection, registry, file_ids) -> dict[int, str]:
    """file id -> the outermost registered folder holding it."""
    known = {lib.id for lib in registry.list()}
    holding = folders_holding(conn)
    return {r["id"]: here[0] for r in conn.execute(
        "SELECT id, volume_id, path_key FROM files WHERE id IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted(file_ids)),)) if (here := [i for i in holding(r["volume_id"], r["path_key"]) if i in known])}
