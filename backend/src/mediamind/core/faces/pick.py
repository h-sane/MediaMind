"""Who else a face could be: the "It's someone else" choices in Who's who.

`everyone` lists every named person in any folder once, under the folder they belong to, so a
name given anywhere can be picked anywhere: one taught in Who's who (it has examples) and one
named in the People view (a named cluster, no examples) alike.

`closest` ranks named people by how much a face looks like their examples, with the sort's own
score (`classify.person_scores`) and no guest penalty: it shows who else the face could be, not
who the sort would choose. People without examples can't be scored, so they are only in
`everyone` until one face of theirs is named in Who's who.
"""

from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass

import numpy as np

from mediamind.core.faces import classify as clf
from mediamind.core.faces.teach import name_key


@dataclass(frozen=True)
class Named:
    name: str
    key: str
    group_library_id: str | None   # the folder they belong to; None when no registered folder has them


def closest(embedding: np.ndarray, pool: dict[str, list[np.ndarray]], exclude: set[str],
            limit: int) -> list[tuple[str, float]]:
    """The `limit` name keys in `pool` (key -> example embeddings) the face looks most like,
    best first, leaving out the keys in `exclude`. Returns [(key, score)]."""
    examples = {k: np.asarray(v, dtype=np.float32) for k, v in pool.items() if k not in exclude and len(v)}
    if not examples:
        return []
    keys, scores = clf.person_scores(np.asarray(embedding, dtype=np.float32)[None], examples)
    order = np.argsort(-scores[0], kind="stable")[:limit]
    return [(keys[j], float(scores[0, j])) for j in order]


def everyone(gp: sqlite3.Connection, registered: set[str], inboxes: set[str]) -> list[Named]:
    """Every named person once (by name key), sorted by name. Their folder is the registered one
    holding most of their examples, else one the People view links them to; an inbox only when
    no other folder has them, since pictures only pass through an inbox."""
    held: dict[str, Counter] = defaultdict(Counter)
    linked: dict[str, set[str]] = defaultdict(set)
    names: dict[str, str] = {}
    for r in gp.execute("SELECT name_key, library_id, MIN(name) AS name, COUNT(*) AS n"
                        " FROM example_cache GROUP BY name_key, library_id"):
        if r["library_id"] in registered:
            held[r["name_key"]][r["library_id"]] += r["n"]
            names.setdefault(r["name_key"], r["name"])
    for r in gp.execute("SELECT g.name, l.library_id FROM global_persons g"
                        " LEFT JOIN global_person_links l ON l.global_person_id = g.id"
                        " WHERE g.name IS NOT NULL AND TRIM(g.name) != ''"):
        key = name_key(r["name"])
        names.setdefault(key, " ".join(r["name"].split()))
        if r["library_id"] in registered:
            linked[key].add(r["library_id"])

    out = []
    for key, name in names.items():
        counts = held.get(key, Counter())
        places = set(counts) | linked.get(key, set())
        group = min(places, key=lambda lib: (lib in inboxes, -counts.get(lib, 0), lib)) if places else None
        out.append(Named(name, key, group))
    out.sort(key=lambda p: p.key)
    return out
