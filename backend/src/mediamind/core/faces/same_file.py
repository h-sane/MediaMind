"""The other faces of a file, once someone in it is known.

A turned or half-hidden face can be too unlike a person's examples to be filed on its own, yet
very like a clear face of them a few seconds away in the same video: same light, same makeup,
same camera. `link` files such faces under that person. A face linked this way vouches for
further ones, at the stricter threshold. Two faces of one frame are never one person.
"""

from __future__ import annotations

from typing import Callable, Hashable

import numpy as np

# Similarity to a face of the same file that is enough: to one the user answered, and to one
# the sort named. LEAD: how much closer it must be to that person than to anyone else in the file.
LINK_SIM_ANSWERED = 0.45
LINK_SIM = 0.50
LEAD = 0.05
ROUNDS = 3


def link(embeddings: np.ndarray, frames: list[int], people: list[Hashable | None], answered: list[bool],
         refused: Callable[[int, Hashable], bool] = lambda i, person: False) -> dict[int, Hashable]:
    """One file's faces. `people[i]` is who face i is already known to be (None: to be decided,
    -1 is not special); `answered[i]` that the user said so. Returns {face index: person} for the
    unknown faces that join one."""
    known = {i: p for i, p in enumerate(people) if p is not None}
    if not known or len(known) == len(people):
        return {}
    unit = embeddings / np.maximum(np.linalg.norm(embeddings, axis=1, keepdims=True), 1e-12)
    taken = {(frames[i], p) for i, p in known.items()}
    found: dict[int, Hashable] = {}
    for _ in range(ROUNDS):
        todo = [i for i in range(len(people)) if i not in known]
        persons = list(set(known.values()))
        if not todo:
            break
        # How far over its threshold each unknown face is for each person: [todo, persons]
        over = np.full((len(todo), len(persons)), -np.inf, dtype=np.float32)
        for j, person in enumerate(persons):
            anchors = [i for i, p in known.items() if p == person]
            need = np.asarray([LINK_SIM_ANSWERED if answered[i] else LINK_SIM for i in anchors], dtype=np.float32)
            over[:, j] = (unit[todo] @ unit[anchors].T - need).max(axis=1)
        picks = []
        for row, i in enumerate(todo):
            best = int(over[row].argmax())
            rest = np.delete(over[row], best)
            if over[row, best] >= 0 and (not len(rest) or over[row, best] - rest.max() >= LEAD):
                picks.append((float(over[row, best]), i, persons[best]))
        joined = False
        for _, i, person in sorted(picks, key=lambda p: -p[0]):
            if (frames[i], person) not in taken and not refused(i, person):
                known[i] = found[i] = person
                taken.add((frames[i], person))
                joined = True
        if not joined:
            break
    return found
