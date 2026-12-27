"""A sort that remembers the last one's scores decides exactly what a sort from nothing decides."""

import numpy as np
import pytest

from mediamind.core.faces import classify as clf
from mediamind.core.faces import score_memory, teach
from mediamind.core.faces.score_memory import KEEP, ScoreMemory
from mediamind.store.db import open_library_db
from test_teach import P, _add_face, _unit


def _folder(rng, people: int, faces: int):
    """Faces around centres that partly look alike, so that many second bests are close calls."""
    shared = rng.normal(size=(4, 32))
    centres = _rows(rng.normal(size=(people, 32)) + shared[rng.integers(4, size=people)] * 1.5)
    near = lambda who, spread: _rows(centres[who] + rng.normal(scale=spread, size=(len(who), 32)))  # noqa: E731
    examples = {f"p{i}": near(np.full(rng.integers(1, 6), i), 0.08) for i in range(people)}
    return near(rng.integers(people, size=faces), 0.12), examples, near


def _rows(x):
    return (x / np.linalg.norm(x, axis=1, keepdims=True)).astype(np.float32)


def _same(got, want):
    assert [(v.person, v.decision, v.bar, v.doubted) for v in got] == [(v.person, v.decision, v.bar, v.doubted) for v in want]
    assert np.allclose([(v.score, v.runner_up) for v in got], [(v.score, v.runner_up) for v in want], atol=1e-5)


@pytest.mark.parametrize("seed", range(5))
def test_remembered_scores_decide_what_a_full_sort_decides(seed):
    rng = np.random.default_rng(seed)
    faces, examples, near = _folder(rng, people=40, faces=300)
    guests = {f"p{i}" for i in range(0, 40, 3)}
    refused = {"p1": near(np.asarray([2, 3]), 0.05)}
    memory = ScoreMemory()
    for step in range(25):  # one long history: the ceilings only get tighter by scoring a face again
        what = rng.integers(6)
        who = f"p{rng.integers(40)}"
        if what == 0 and len(examples) > 5:                        # nobody's examples any more
            examples.pop(who, None)
        elif what == 1 and who in examples and len(examples[who]) > 1:  # one taken back
            examples[who] = examples[who][1:]
        elif what == 2:                                            # a member becomes a guest, or the reverse
            guests ^= {who}
        elif what == 3:                                            # new files
            faces = np.vstack([faces[rng.permutation(len(faces))][:280], near(rng.integers(40, size=30), 0.12)])
        else:                                                      # an answer, or somebody new
            more = near(np.asarray([int(who[1:])]), 0.1)
            examples[who] = np.vstack([examples[who], more]) if who in examples else more
        args = dict(guests=frozenset(guests), refused=refused)
        _same(clf.classify(faces, dict(examples), memory=memory, **args), clf.classify(faces, dict(examples), **args))


def test_one_answer_compares_the_faces_with_one_person():
    rng = np.random.default_rng(9)
    faces, examples, near = _folder(rng, people=60, faces=400)
    memory = ScoreMemory()
    clf.classify(faces, examples, memory=memory)
    assert memory.compared == 400 * 60
    clf.classify(faces, examples, memory=memory)
    assert memory.compared == 0
    examples["p7"] = np.vstack([examples["p7"], near(np.asarray([7]), 0.1)])
    clf.classify(faces, examples, memory=memory)
    assert 400 <= memory.compared < 400 * 60 / 5  # that person, and the few faces that had to be certain


@pytest.mark.parametrize("people", [1, 2, KEEP, KEEP + 1, KEEP + 2])
def test_few_people(people):
    rng = np.random.default_rng(people)
    faces, examples, _ = _folder(rng, people=people, faces=50)
    memory = ScoreMemory()
    for _ in range(2):
        _same(clf.classify(faces, examples, memory=memory), clf.classify(faces, examples))
    del examples["p0"]
    got = clf.classify(faces, examples, memory=memory)
    _same(got, clf.classify(faces, examples))
    assert people > 1 or all(v.decision == clf.UNKNOWN and v.person is None for v in got)


def test_the_app_keeps_each_folders_scores_and_only_so_many(monkeypatch):
    monkeypatch.setattr(score_memory, "_folders", type(score_memory._folders)())
    first = score_memory.of("a", P)
    assert score_memory.of("a", P) is first and score_memory.of("b", P) is not first
    for i in range(score_memory.FOLDERS):
        score_memory.of(f"more{i}", P)
    assert len(score_memory._folders) == score_memory.FOLDERS
    assert score_memory.of("a", P) is not first


def test_a_sort_after_an_answer_uses_the_new_example(tmp_path):
    rng = np.random.default_rng(3)
    a, b = _unit(rng.normal(size=64)), _unit(rng.normal(size=64))
    near = lambda c: _unit(c + rng.normal(scale=0.05, size=64))  # noqa: E731
    conn = open_library_db(tmp_path)
    teach.add_examples(conn, [_add_face(conn, i, near(a)) for i in range(3)], name="Kestrel")
    waiting = [_add_face(conn, 10 + i, near(b)) for i in range(4)]
    conn.commit()
    memory = ScoreMemory()
    person = lambda f: conn.execute(  # noqa: E731
        "SELECT p.name FROM faces f LEFT JOIN persons p ON p.id = f.person_id WHERE f.id = ?", (f,)).fetchone()[0]
    teach.apply_teaching(conn, P, memory=memory)
    assert [person(f) for f in waiting] == [None] * 4
    teach.add_examples(conn, waiting[:3], name="Willow")
    teach.apply_teaching(conn, P, memory=memory)
    assert person(waiting[3]) == "Willow"
    teach.remove_examples(conn, waiting[:2])
    teach.apply_teaching(conn, P, memory=memory)
    again = teach.apply_teaching(conn, P)  # from nothing: finds nothing to change
    assert (again["attached"], again["detached"]) == (0, 0)
    conn.close()
