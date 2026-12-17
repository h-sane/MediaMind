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

from mediamind.core import example_cache
from mediamind.core.faces import classify as clf
from mediamind.core.faces.teach import name_key


@dataclass(frozen=True)
class Named:
    name: str
    key: str
    group_library_id: str | None   # the folder they belong to; None when no registered folder has them


class Scorer:
    """`classify.person_scores` for one face at a time against a fixed pool, with the pool's work
    (unit examples, centres) done once: one matrix product per face instead of one per person."""

    def __init__(self, pool: dict[str, list[np.ndarray]], top_k: int = clf.TOP_K):
        self.keys = [k for k, v in pool.items() if len(v)]
        pool = {k: clf.distinct(np.asarray(pool[k], dtype=np.float32).reshape(len(pool[k]), -1)) for k in self.keys}
        counts = np.asarray([len(pool[k]) for k in self.keys], dtype=np.int64)
        self._index = {k: j for j, k in enumerate(self.keys)}
        if not self.keys:
            return
        E = clf._unit(np.concatenate([np.asarray(pool[k], dtype=np.float32).reshape(len(pool[k]), -1)
                                      for k in self.keys]))
        starts = np.concatenate([[0], np.cumsum(counts)[:-1]])
        self._E = E
        self._seg = np.repeat(np.arange(len(self.keys)), counts)
        self._starts = starts
        self._take = np.minimum(counts, top_k).astype(np.float32)
        self._top_k = top_k
        self._centres = clf._unit(np.add.reduceat(E, starts, axis=0) / counts[:, None].astype(np.float32))

    def scores(self, embedding: np.ndarray) -> np.ndarray:
        """[n_people] scores, in `keys` order."""
        f = clf._unit(np.asarray(embedding, dtype=np.float32).reshape(-1))
        sims = self._E @ f
        # Best first within each person; the first top_k of each are their nearest examples.
        order = np.lexsort((-sims, self._seg))
        rank = np.arange(len(order)) - self._starts[self._seg[order]]
        kept = order[rank < self._top_k]
        nearest = np.bincount(self._seg[kept], weights=sims[kept], minlength=len(self.keys)) / self._take
        return ((1 - clf.CENTRE_WEIGHT) * nearest.astype(np.float32)
                + clf.CENTRE_WEIGHT * (self._centres @ f)).astype(np.float32)

    def closest(self, embedding: np.ndarray, exclude: set[str], limit: int) -> list[tuple[str, float]]:
        keep = [j for j, k in enumerate(self.keys) if k not in exclude]
        if not keep:
            return []
        scores = self.scores(embedding)[keep]
        order = np.argsort(-scores, kind="stable")[:limit]
        return [(self.keys[keep[j]], float(scores[j])) for j in order]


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


def everyone(gp: sqlite3.Connection, registered: set[str], inboxes: set[str], fresh: bool = True) -> list[Named]:
    """Every named person once (by name key), sorted by name. Their folder is the registered one
    holding most of their examples, else one the People view links them to; an inbox only when
    no other folder has them, since pictures only pass through an inbox."""
    held: dict[str, Counter] = defaultdict(Counter)
    linked: dict[str, set[str]] = defaultdict(set)
    names: dict[str, str] = {}
    for library_id, _, key, name in example_cache.rows(gp, fresh=fresh):
        if library_id in registered:
            held[key][library_id] += 1
            names.setdefault(key, name)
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
