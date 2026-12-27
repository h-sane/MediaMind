"""Classify faces against user-named example faces (teach-who's-who).

Replaces DBSCAN for libraries where the user has named examples. Open-set:
a face goes to a person only if it clearly matches that person's examples AND
beats the runner-up by a margin; lookalikes (same-group members) and
background strangers fall to pending review or unknown instead of being
silently glued onto someone. See docs/PEOPLE_TEACHING_DESIGN.md §3.2.

Examples may come from any library (people are recognised everywhere), so the
caller passes them in as plain arrays keyed by a person key.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Hashable

import numpy as np

from mediamind.core.faces.score_memory import ScoreMemory

# Calibration knobs — measured on the bands library, not fixed laws.
# AUTO_SIM from a leave-one-file-out replay of the answered faces (2026-12-17), with each example
# counted once (`distinct`): 0.40 files more than 0.42 did on the repeated pool, with fewer wrong.
# The two belong together: re-measure if what counts as an example changes.
AUTO_SIM = 0.40
SUGGEST_SIM = 0.32
MARGIN = 0.08
TOP_K = 3

# Someone known from one or two looks needs a closer match before a face is filed without asking: on
# one example, AUTO_SIM filed three to four times as many strangers as it does on three (replay of
# the answered faces, 2026-12-25). These bars bring all of them to about the same rate; what falls
# between becomes a question. Looks, not faces: frames of one video a moment apart are one.
SAME_LOOK = 0.70
BARS = {1: 0.48, 2: 0.42}

# A score is mostly the nearest examples, partly the centre of all of them: the centre does not
# move for one odd example, the nearest ones know the person's different looks.
CENTRE_WEIGHT = 0.3

# A guest (named only in other folders) is scored this much lower than a member of the folder
# being sorted. When a guest was the best guess it was almost always wrong; with the penalty,
# more faces were filed and none wrongly.
GUEST_PENALTY = 0.10

# Frames of one video that agree: VIDEO_VOTE_FRAMES or more frames whose best guess is the same
# person at VIDEO_VOTE_SIM or more (with the margin) file those frames under them. Replayed on
# answered faces, this filed noticeably more with no new mistakes.
VIDEO_VOTE_FRAMES = 2
VIDEO_VOTE_SIM = 0.36

AUTO = "auto"
PENDING = "pending"
UNKNOWN = "unknown"


@dataclass(frozen=True)
class Verdict:
    person: Hashable | None   # best candidate (None only when there are no examples)
    score: float
    runner_up: float
    decision: str             # AUTO | PENDING | UNKNOWN
    bar: float = AUTO_SIM     # what this person's score had to reach to be filed without asking
    doubted: bool = False     # closer to a face the user refused for this person than to their examples


def _unit(x: np.ndarray) -> np.ndarray:
    x = np.asarray(x, dtype=np.float32)
    return x / np.maximum(np.linalg.norm(x, axis=-1, keepdims=True), 1e-12)


def distinct(examples: np.ndarray) -> np.ndarray:
    """Each example face once. A file inside nested registered folders reaches the pool once per
    folder, and repeats would turn "the nearest TOP_K examples" into the nearest one, TOP_K times."""
    e = np.ascontiguousarray(examples, dtype=np.float32)
    if len(e) < 2:
        return e
    _, first = np.unique(e.view(np.dtype((np.void, e.shape[1] * 4))).ravel(), return_index=True)
    return e[np.sort(first)]


def looks(examples: np.ndarray, enough: int = TOP_K) -> int:
    """How many different looks these examples show, counted up to `enough`."""
    kept: list[np.ndarray] = []
    for e in _unit(examples):
        if all(float(e @ k) < SAME_LOOK for k in kept):
            kept.append(e)
            if len(kept) >= enough:
                break
    return len(kept)


def bar_for(examples: np.ndarray, auto_sim: float = AUTO_SIM) -> float:
    """The score a face needs to be filed under the person with these examples without asking."""
    return max(auto_sim, BARS.get(looks(examples), auto_sim))


def _doubted(faces: np.ndarray, examples: np.ndarray, refused: np.ndarray) -> np.ndarray:
    """Which faces look more like one the user refused for this person than like any example of them."""
    f = _unit(faces)
    return (f @ _unit(refused).T).max(axis=1) > (f @ _unit(examples).T).max(axis=1)


# Faces are scored per block: the block against everyone's examples in one product, which keeps
# the table small (block x all examples) and reads each face once instead of once per person.
_BLOCK = 2048


def person_scores(faces: np.ndarray, examples: dict[Hashable, np.ndarray], top_k: int = TOP_K) -> tuple[list, np.ndarray]:
    """Score every face against every person: the mean of the top-k similarities to that
    person's examples, blended with the similarity to the centre of all of them (the centre
    alone is poor: a centre of stage and selfie shots looks like neither).
    Returns (keys, [n_faces, n_people]).

    One product per block of faces with everyone's examples side by side: one product per
    person read all the faces again for each of 500 people (6.3 s at 47,000 faces and 11,000
    examples, now about 4 s; most of what is left is picking each person's nearest few, see
    docs/WHOS_WHO_SPEED.md)."""
    keys = [k for k, e in examples.items() if len(e)]
    F = _unit(faces)
    out = np.empty((len(F), len(keys)), dtype=np.float32)
    if not keys or not len(F):
        return keys, out
    units = [_unit(distinct(examples[k])) for k in keys]
    E = np.concatenate(units)
    centres = np.stack([_unit(e.mean(axis=0)) for e in units])
    bounds = np.cumsum([0] + [len(e) for e in units])

    def block(start: int) -> None:
        Fb = F[start:start + _BLOCK]
        rows = slice(start, start + len(Fb))
        sims = Fb @ E.T
        centre = Fb @ centres.T
        for j in range(len(keys)):
            part = sims[:, bounds[j]:bounds[j + 1]]
            cut = part.shape[1] - min(top_k, part.shape[1])
            nearest = np.partition(part, cut, axis=1)[:, cut:].mean(axis=1)
            out[rows, j] = (1 - CENTRE_WEIGHT) * nearest + CENTRE_WEIGHT * centre[:, j]

    starts = range(0, len(F), _BLOCK)
    if len(starts) == 1:
        block(0)
    else:  # numpy lets go of Python while it works: a third less time, more threads gain nothing
        with ThreadPoolExecutor(2, thread_name_prefix="face-scores") as pool:
            list(pool.map(block, starts))
    return keys, out


def classify(
    faces: np.ndarray,
    examples: dict[Hashable, np.ndarray],
    *,
    auto_sim: float = AUTO_SIM,
    suggest_sim: float = SUGGEST_SIM,
    margin: float = MARGIN,
    top_k: int = TOP_K,
    guests: frozenset | set = frozenset(),
    guest_penalty: float = GUEST_PENALTY,
    refused: dict[Hashable, np.ndarray] | None = None,
    memory: ScoreMemory | None = None,
) -> list[Verdict]:
    """`guests`: people not of this folder; they must beat its members by `guest_penalty`.
    Scores in the verdicts are after the penalty.
    `refused`: per person, faces the user said are not them. A face closer to one of those than to
    their examples was them in 1 of 12 answers, at any score, so it goes one step down: what
    would be filed is asked about, what would be asked about is left alone.
    `memory`: what the last sort of these faces worked out; only what changed since is scored."""
    faces = np.asarray(faces, dtype=np.float32).reshape(-1, faces.shape[-1] if len(faces) else 1)
    examples = {k: e for k, e in examples.items() if len(e)}
    if not examples or not len(faces):
        return [Verdict(None, 0.0, 0.0, UNKNOWN) for _ in range(len(faces))]

    def score(of: np.ndarray, people: list) -> np.ndarray:
        S = person_scores(of, {k: examples[k] for k in people}, top_k)[1]
        return S - np.asarray([guest_penalty if k in guests else 0.0 for k in people], dtype=np.float32)

    keys, winner, first, second = (memory or ScoreMemory()).best_two(faces, examples, guests, score)
    bars = {j: bar_for(examples[keys[j]], auto_sim) for j in set(winner.tolist())}
    doubted = np.zeros(len(faces), dtype=bool)
    for j in bars if refused else ():
        no = refused.get(keys[j])
        if no is not None and len(no):
            at = np.flatnonzero((winner == j) & (first >= suggest_sim))
            if len(at):
                doubted[at] = _doubted(faces[at], examples[keys[j]], no)
    verdicts = []
    for i in range(len(faces)):
        best = winner[i]
        s1 = float(first[i])
        s2 = float(second[i]) if len(keys) > 1 else -1.0
        sure = s1 >= bars[best] and s1 - s2 >= margin
        if sure and not doubted[i]:
            d = AUTO
        elif sure or (s1 >= suggest_sim and not doubted[i]):
            d = PENDING
        else:
            d = UNKNOWN
        verdicts.append(Verdict(keys[best], s1, s2, d, bars[best], bool(doubted[i])))
    return verdicts


if __name__ == "__main__":
    rng = np.random.default_rng(0)
    a, b = _unit(rng.normal(size=512)), _unit(rng.normal(size=512))
    look = _unit(a + b * 0.9)  # halfway between a and b: a lookalike

    def near(c, n):
        return _unit(c + rng.normal(scale=0.03, size=(n, 512)))

    ex = {"A": near(a, 5), "B": near(b, 5)}
    v = classify(np.vstack([near(a, 1), near(b, 1), look[None], _unit(rng.normal(size=(1, 512)))]), ex)
    assert (v[0].person, v[0].decision) == ("A", AUTO)
    assert (v[1].person, v[1].decision) == ("B", AUTO)
    assert v[2].decision == PENDING, v[2]      # lookalike is asked about, never auto-assigned
    assert v[3].decision == UNKNOWN, v[3]      # stranger is not glued onto anyone
    assert classify(near(a, 2), {})[0].decision == UNKNOWN
    c = _unit(rng.normal(size=512))
    half = _unit(a * 0.45 + c * (1 - 0.45 ** 2) ** 0.5)          # 0.45 like a
    burst = _unit(a + rng.normal(scale=0.005, size=(5, 512)))
    varied = np.stack([_unit(a + _unit(rng.normal(size=512)) * 1.1) for _ in range(6)])
    assert (looks(burst), looks(varied)) == (1, 3)
    assert classify(half[None], {"A": burst})[0].decision == PENDING  # one look: asked, not filed
    v = classify(half[None], {"A": burst}, refused={"A": near(c, 1)})[0]
    assert v.decision == UNKNOWN and v.doubted                        # like a face already refused
    print("classify self-check ok")
