"""What a sort worked out about each face, kept for the next one, so that naming one person compares
the faces with that person and not with all 500 again.

For each face only its few best people are kept (`KEEP`), and a ceiling: nobody left out scores above
it. A sort needs a face's best two. After some people's examples changed, the faces are scored against
those people alone and the result is put together with what was kept; where the second best is not
above the ceiling, the answer is not certain and that face is scored against everyone again. So the
decisions are the ones a full sort makes, never an estimate.

Nothing here can be out of date: a face is known by its numbers and a person by the numbers of all
their examples, so whatever changed (an answer, a rescan, a merge, another program) is simply not
found and is worked out again. Kept in memory only, a few MB for a folder of 50,000 faces."""

from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import Callable, Hashable

import numpy as np

from mediamind.config import app_data_dir

KEEP = 8              # people kept per face
MOSTLY_NEW = 1 / 3    # with more of the people than this changed, scoring everyone is as quick
FOLDERS = 16          # folders remembered, the last sorted ones

# (faces, people) -> [n_faces, n_people], higher is closer
Score = Callable[[np.ndarray, list], np.ndarray]


@dataclass(frozen=True)
class _Kept:
    faces: np.ndarray                 # sorted: one number per face, from its embedding
    people: list                      # what the columns of `best` count into
    prints: dict[Hashable, int]       # person -> their examples (and whether they are a guest) in one number
    best: np.ndarray                  # [n, KEEP] places in `people`, best first; -1 where there is nobody
    scores: np.ndarray                # [n, KEEP]
    ceiling: np.ndarray               # [n] nobody missing from `best` scores above this


def _numbers(rows: np.ndarray) -> list[int]:
    return [hash(r.tobytes()) for r in rows]


def _top(people: np.ndarray, scores: np.ndarray, ceiling: np.ndarray):
    """The KEEP best of each row, best first, and the ceiling with those left out now counted in."""
    if scores.shape[1] > KEEP + 1:  # only the KEEP + 1 best need sorting
        near = np.argpartition(scores, scores.shape[1] - KEEP - 1, axis=1)[:, -KEEP - 1:]
        people, scores = np.take_along_axis(people, near, axis=1), np.take_along_axis(scores, near, axis=1)
    order = np.argsort(-scores, axis=1, kind="stable")
    if order.shape[1] > KEEP:
        ceiling = np.maximum(ceiling, np.take_along_axis(scores, order[:, KEEP:KEEP + 1], axis=1)[:, 0])
    order = order[:, :KEEP]
    best, top = np.take_along_axis(people, order, axis=1), np.take_along_axis(scores, order, axis=1)
    if (short := KEEP - best.shape[1]) > 0:
        best = np.pad(best, ((0, 0), (0, short)), constant_values=-1)
        top = np.pad(top, ((0, 0), (0, short)), constant_values=-np.inf)
    return best, top, ceiling


class ScoreMemory:
    """One folder's faces under one face model."""

    def __init__(self) -> None:
        self._kept: _Kept | None = None
        self.compared = 0  # face-person pairs scored by the last sort, for the log and the tests

    def best_two(self, faces: np.ndarray, examples: dict[Hashable, np.ndarray], guests, score: Score):
        """(people, place of the best one, their score, the runner-up's score) for each face.
        `score` must be the same function of a face and a person's examples (and `guests`) every time."""
        people = list(examples)
        prints = {k: hash((frozenset(_numbers(e)), k in guests)) for k, e in examples.items()}
        ids = np.asarray(_numbers(faces), dtype=np.int64)
        kept = self._kept  # read once: another sort may put its own there meanwhile
        self.compared = 0

        n = len(faces)
        best = np.full((n, KEEP), -1, dtype=np.int32)
        scores = np.full((n, KEEP), -np.inf, dtype=np.float32)
        ceiling = np.full(n, -np.inf, dtype=np.float32)
        todo = np.ones(n, dtype=bool)

        changed = [k for k in people if kept is None or kept.prints.get(k) != prints[k]]
        if kept is not None and len(kept.faces) and len(changed) <= len(people) * MOSTLY_NEW:
            at = np.minimum(np.searchsorted(kept.faces, ids), len(kept.faces) - 1)
            known = np.flatnonzero(kept.faces[at] == ids)
            at = at[known]
            # Where each kept person is now; -1 for the changed and the gone, and for "nobody" (-1 itself).
            place = {k: i for i, k in enumerate(people)}
            same = set(people).difference(changed)
            now = np.asarray([place[k] if k in same else -1 for k in kept.people] + [-1], dtype=np.int32)
            who = now[kept.best[at]]
            what = np.where(who < 0, -np.inf, kept.scores[at])
            if changed and len(known):
                fresh = self._score(score, faces[known], changed)
                who = np.hstack([who, np.broadcast_to(np.asarray([place[k] for k in changed], dtype=np.int32), fresh.shape)])
                what = np.hstack([what, fresh])
            b, s, c = _top(who, what.astype(np.float32), kept.ceiling[at])
            certain = s[:, 1] >= c
            put = known[certain]
            best[put], scores[put], ceiling[put] = b[certain], s[certain], c[certain]
            todo[put] = False

        rest = np.flatnonzero(todo)
        if len(rest):
            all_of = self._score(score, faces[rest], people)
            best[rest], scores[rest], ceiling[rest] = _top(
                np.broadcast_to(np.arange(len(people), dtype=np.int32), all_of.shape), all_of, ceiling[rest])

        ids, first = np.unique(ids, return_index=True)
        self._kept = _Kept(ids, people, prints, best[first], scores[first], ceiling[first])
        return people, best[:, 0], scores[:, 0], scores[:, 1]

    def _score(self, score: Score, faces: np.ndarray, people: list) -> np.ndarray:
        self.compared += len(faces) * len(people)
        return score(faces, people)


_lock = threading.Lock()
_folders: OrderedDict[tuple, ScoreMemory] = OrderedDict()


def of(library_id: str, provider_id: str) -> ScoreMemory:
    key = (str(app_data_dir()), library_id, provider_id)
    with _lock:
        memory = _folders.setdefault(key, ScoreMemory())
        _folders.move_to_end(key)
        while len(_folders) > FOLDERS:
            _folders.popitem(last=False)
    return memory
