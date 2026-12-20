"""Two names that look like one person: which pairs to ask about, and folding one name into
the other. Nothing is merged without the user's yes, and no file is touched."""

from __future__ import annotations

import logging
from contextlib import closing
from difflib import SequenceMatcher
from functools import lru_cache
from itertools import combinations

import numpy as np

from mediamind.core.faces.teach import name_key
from mediamind.store import global_people as gp_store
from mediamind.store import inbox_writes
from mediamind.store import persons as persons_store
from mediamind.store.db import open_library_db, reads_unified
from mediamind.store.unified_overview import app_wide

logger = logging.getLogger("mediamind.same_person")


@lru_cache(maxsize=200_000)  # every pair of names is asked again at each refresh of People
def alike_names(a: str, b: str) -> bool:
    """Two name keys that may be one person's: one is the other with words left out, or they are
    a spelling apart. Sharing a word is not enough: it pairs everyone with one surname."""
    words_a, words_b = set(a.split()), set(b.split())
    return (words_a < words_b or words_b < words_a
            or (min(len(a), len(b)) >= 5 and _close_spelling(a, b)))


def _close_spelling(a: str, b: str) -> bool:
    match = SequenceMatcher(None, a, b)  # the two quick ones are upper bounds of the third
    return match.real_quick_ratio() >= 0.85 and match.quick_ratio() >= 0.85 and match.ratio() >= 0.85


def pairs(entries: list, centroids: dict, examples: dict,
          not_same: set[frozenset[str]]) -> list[tuple[str, str, float]]:
    """(entry id, entry id, similarity) for named people whose faces are very alike, or whose
    names are (similarity 0 when the faces say nothing). Alike or shared-word names lead, then
    the likeliest."""
    by_provider: dict[str, list[tuple]] = {}
    examples_of: dict[str, list[tuple[str, np.ndarray]]] = {}  # name key -> (provider, sum), read once
    for (provider, key), total in examples.items():
        examples_of.setdefault(key, []).append((provider, total))
    for e in entries:
        if not e.name:
            continue
        # A person in several folders of the one index has one centre, not one a folder.
        found: dict[str, dict[bytes, np.ndarray]] = {}
        for m in e.members:
            hit = centroids.get((m.library_id, m.local_person_id))
            if hit is not None:
                found.setdefault(hit[0], {})[hit[1].tobytes()] = hit[1]
        for provider, total in examples_of.get(name_key(e.name), ()):
            if np.linalg.norm(total):
                found.setdefault(provider, {})["examples"] = total / np.linalg.norm(total)
        for provider, vectors in found.items():
            mean = np.sum(list(vectors.values()), axis=0)
            length = np.linalg.norm(mean)
            if length:
                by_provider.setdefault(provider, []).append((e.id, name_key(e.name), mean / length))
    named = [(e.id, name_key(e.name)) for e in entries if e.name]
    keys = dict(named)
    likeness: dict[tuple[str, str], float] = {}  # (entry, entry) -> face similarity

    def apart(a: str, b: str) -> bool:
        return keys[a] != keys[b] and frozenset((keys[a], keys[b])) not in not_same

    for people in by_provider.values():
        matrix = np.stack([p[2] for p in people])
        sims = matrix @ matrix.T
        for i, j in np.argwhere(np.triu(sims >= persons_store.MERGE_SUGGESTION_MIN_SIM, k=1)):
            a, b = people[i][0], people[j][0]
            if apart(a, b):
                pair = tuple(sorted((a, b)))
                likeness[pair] = max(float(sims[i, j]), likeness.get(pair, 0.0))
    for (a, key_a), (b, key_b) in combinations(named, 2):
        if apart(a, b) and alike_names(key_a, key_b):
            likeness.setdefault(tuple(sorted((a, b))), 0.0)

    def rank(item) -> tuple:
        (a, b), similarity = item
        close = bool(set(keys[a].split()) & set(keys[b].split())) or alike_names(keys[a], keys[b])
        return close, similarity, a, b

    best = sorted(likeness.items(), key=rank, reverse=True)[: persons_store.MAX_MERGE_SUGGESTIONS]
    return [(a, b, sim) for (a, b), sim in best]


def _named(conn, key: str) -> list[int]:
    return [r["id"] for r in conn.execute("SELECT id, name FROM persons WHERE name IS NOT NULL ORDER BY id")
            if name_key(r["name"]) == key]


def _fold(conn, keep: str, keep_key: str, drop_key: str) -> dict[int, int]:
    """In one index: everyone called `drop` becomes `keep`. Returns {old number: new number}."""
    kept = _named(conn, keep_key)
    moved: dict[int, int] = {}
    for pid in _named(conn, drop_key):
        if kept and persons_store.merge_persons(conn, pid, kept[0]):
            moved[pid] = kept[0]
        else:  # nobody called `keep` here (or another face model): the name is all that changes
            persons_store.rename_person(conn, pid, keep)
    return moved


def merge_names(registry, keep: str, drop: str) -> None:
    """Fold `drop` into `keep` everywhere: faces, Nos, tags, folders and the name itself."""
    keep, keep_key, drop_key = " ".join(keep.split()), name_key(keep), name_key(drop)
    moved: dict[tuple[str | None, int], int] = {}
    touched: list[str] = []
    if reads_unified():
        with closing(app_wide()) as conn:
            moved = {(None, old): new for old, new in _fold(conn, keep, keep_key, drop_key).items()}
    else:
        conns = []
        try:
            for lib in registry.list():  # all open before any is changed: a half merge is two people again
                conns.append((lib, open_library_db(lib.root)))
            for lib, conn in conns:
                if _named(conn, drop_key):
                    touched.append(lib.id)
                    moved.update({(lib.id, old): new for old, new in _fold(conn, keep, keep_key, drop_key).items()})
        finally:
            for _, conn in conns:
                conn.close()

    gp = gp_store.open_global_db()
    try:
        people = gp_store.list_global_persons(gp)
        target = next((p for p in people if name_key(p.name) == keep_key), None)
        for old in [p for p in people if name_key(p.name) == drop_key]:
            if target is None:
                gp_store.rename_global_person(gp, old.id, keep)
                target = gp_store.get_global_person(gp, old.id)
                continue
            if old.primary_location and not target.primary_location:
                gp_store.set_primary_location(gp, target.id, old.primary_location)
            for link in gp_store.links_for_global(gp, old.id):
                scope = None if reads_unified() else link.library_id
                pid = moved.get((scope, link.local_person_id), link.local_person_id)
                gp_store.link(gp, target.id, link.library_id, pid, link.provider_id)
            gp_store.delete_global_person(gp, old.id)
        inbox_writes.rename_in_group_rules(gp, drop_key, keep_key, keep, name_key)
        gp.commit()
    finally:
        gp.close()
    if touched:
        from mediamind.core import example_cache

        example_cache.refresh(registry, touched)
    logger.info("two names merged into one (%d person record(s) folded)", len(moved))
