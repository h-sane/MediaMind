"""Which people of the folder indexes are one person (blueprint merge rule 2)."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from mediamind.store.persons import SUGGEST_MATCH_THRESHOLD

Key = tuple[str, int]  # (library id, person id in that library)


@dataclass
class Person:
    key: Key
    name: str | None
    provider_id: str
    centroid: np.ndarray | None
    primary_folder: str | None  # relative to the folder this record is from
    membership: str | None
    home: str | None = None     # the same folder in full, so two folders' answers compare


def merge(people: list[Person], links: list[list[Key]], not_same: set[frozenset[Key]],
          conflicts: list[tuple[str, str, dict]], shared_faces: list[tuple] = ()) -> list[list[Person]]:
    """Groups of records that are one person. `links` are the user's cross-folder links,
    `not_same` the pairs the user said are different people, `shared_faces` the pairs that two
    folders put on one and the same face, each with that face. A conflict is (kind, what to read,
    what an answer needs: the person keys and, for one face, the face)."""
    by_key = {p.key: p for p in people}
    group_of: dict[Key, list[Person]] = {p.key: [p] for p in people}

    def join(a: Person, b: Person) -> bool:
        x, y = group_of[a.key], group_of[b.key]
        if x is y:
            return True
        # Any pair across the two groups, so a "not the same" cannot be got round through a third.
        if any(frozenset((m.key, n.key)) in not_same for m in x for n in y):
            conflicts.append(("kept_apart", f"{a.name or a.key} / {b.name or b.key}: answered not the same",
                              {"persons": [a.key, b.key]}))
            return False
        x.extend(y)
        for m in y:
            group_of[m.key] = x
        return True

    for linked in links:
        known = [by_key[k] for k in linked if k in by_key]
        done: list[Person] = []
        for person in known:
            any(join(other, person) for other in done if other.provider_id == person.provider_id)
            done.append(person)

    for first, second, face in shared_faces:
        a, b = by_key.get(first), by_key.get(second)
        if a is None or b is None:
            continue
        # Over the whole groups: an unnamed record must not carry two different names together.
        names = {m.name.casefold() for m in (*group_of[first], *group_of[second]) if m.name}
        if len(names) > 1:
            conflicts.append(("face_named_two_ways", " / ".join(sorted(names)),
                              {"persons": [a.key, b.key], "face": face}))
        else:
            join(a, b)

    named: dict[tuple[str, str], list[Person]] = {}
    for p in people:
        if p.name:
            named.setdefault((p.name.casefold(), p.provider_id), []).append(p)
    for same_name in named.values():
        for i, a in enumerate(same_name):
            for b in same_name[i + 1:]:
                if _alike(a, b):
                    join(a, b)
        groups = {id(group_of[p.key]) for p in same_name}
        if len(groups) > 1:
            one_of_each = list({id(group_of[p.key]): p.key for p in same_name}.values())
            conflicts.append(("split_name", f"{same_name[0].name}: {len(groups)} separate people",
                              {"persons": one_of_each}))

    out = list({id(g): g for g in group_of.values()}.values())
    for group in out:
        homes = {p.home.casefold() for p in group if p.home}
        if len(homes) > 1:
            name = next((p.name for p in group if p.name), None)
            conflicts.append(("two_home_folders", f"{name}: {len(homes)} home folders",
                              {"persons": [group[0].key]}))
    return out


def _alike(a: Person, b: Person) -> bool:
    if a.centroid is None or b.centroid is None or a.centroid.shape != b.centroid.shape:
        return False
    norms = float(np.linalg.norm(a.centroid) * np.linalg.norm(b.centroid))
    return norms > 0 and float(np.dot(a.centroid, b.centroid)) / norms >= SUGGEST_MATCH_THRESHOLD
