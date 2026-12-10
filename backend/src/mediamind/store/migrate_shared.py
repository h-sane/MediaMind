"""Carries the shared people store (global_people.sqlite3) into the app-wide index.

Its rows keep their own ids; the ids that pointed into a folder index are translated through
`id_map`. A row about a person or face that is no longer there is left behind, and counted.
"""

from __future__ import annotations

import sqlite3
from collections import Counter

# Tables whose rows name a folder's person or face: (column holding the library, column to translate).
_TRANSLATED = {
    "global_person_links": (("library_id", "local_person_id", "person"),),
    "dismissed_global_links": (("library_id_a", "local_person_id_a", "person"),
                               ("library_id_b", "local_person_id_b", "person")),
    "unknown_faces": (("library_id", "face_id", "face"),),
}


def copy_shared(old: sqlite3.Connection, new: sqlite3.Connection, source: Counter, carried: Counter,
                folded: Counter, dropped: Counter) -> None:
    ids = {(r[0], r[1], r[2]): r[3] for r in new.execute(
        "SELECT library_id, kind, old_id, new_id FROM id_map WHERE new_id <> 0")}
    tables = [r[0] for r in old.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY rowid")]
    for table in tables:
        # Suggestions remembers a filed batch by its rowid, which a text primary key does not keep.
        columns = "rowid, *" if table == "global_move_actions" else "*"
        for r in old.execute(f"SELECT {columns} FROM {table} ORDER BY rowid"):
            source[table] += 1
            row = dict(r)
            for library, column, kind in _TRANSLATED.get(table, ()):
                row[column] = ids.get((row[library], kind, row[column]))
            if any(row[column] is None for _, column, _ in _TRANSLATED.get(table, ())):
                dropped[table] += 1
                continue
            added = new.execute(
                f"INSERT OR IGNORE INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                tuple(row.values())).rowcount
            (carried if added else folded)[table] += 1
    for table in tables:
        got = new.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        if got != carried[table] or source[table] != got + folded[table] + dropped[table]:
            raise ValueError(f"{table}: read {source[table]} but carried {got}")


def remap_layout(layout: dict, index: sqlite3.Connection) -> dict:
    """`people_layout.json` with each `p:<folder>:<person>` key carrying the person's new number.
    A key whose person is gone is left as it is: no new number can be mistaken for it."""
    ids = {(r[0], r[1]): r[2] for r in index.execute(
        "SELECT library_id, old_id, new_id FROM id_map WHERE kind = 'person' AND new_id <> 0")}

    def key(old: str) -> str:
        kind, _, rest = old.partition(":")
        library, _, number = rest.rpartition(":")
        if kind != "p" or not number.isdigit() or (library, int(number)) not in ids:
            return old
        return f"p:{library}:{ids[(library, int(number))]}"

    out = dict(layout)
    for name in ("pins", "hidden", "unusable"):
        out[name] = list(dict.fromkeys(map(key, layout.get(name, []))))
    out["collections"] = [{**c, "members": list(dict.fromkeys(map(key, c.get("members", []))))}
                          for c in layout.get("collections", [])]
    return out
