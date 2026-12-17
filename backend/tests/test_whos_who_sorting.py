"""Sorting judges by distinct examples, and only ever asks about a named person."""

import sqlite3
from pathlib import Path

import numpy as np

from mediamind.core import placement
from mediamind.core.faces import classify as clf
from mediamind.core.faces.pick import Scorer
from mediamind.store import face_writes


def _examples():
    rng = np.random.default_rng(3)
    return rng.normal(size=(6, 64)).astype(np.float32), rng.normal(size=(1, 64)).astype(np.float32)


def test_repeated_examples_do_not_change_a_score():
    e, face = _examples()
    once = clf.person_scores(face, {"a": e})[1]
    thrice = clf.person_scores(face, {"a": np.repeat(e, 3, axis=0)})[1]
    assert np.allclose(once, thrice, atol=1e-6)


def test_repeated_examples_do_not_change_the_closest_people():
    e, face = _examples()
    once = Scorer({"a": list(e)}).scores(face[0])
    thrice = Scorer({"a": list(np.repeat(e, 3, axis=0))}).scores(face[0])
    assert np.allclose(once, thrice, atol=1e-6)


def test_no_question_about_an_unnamed_group_or_a_removed_person():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE persons (id INTEGER PRIMARY KEY, name TEXT)")
    conn.execute("CREATE TABLE pending_matches (face_id, person_id, confidence, decision)")
    conn.executemany("INSERT INTO persons VALUES (?, ?)", [(1, "Kestrel"), (2, None)])
    assert face_writes.add_pending_match(conn, 10, 1, 0.35)
    assert not face_writes.add_pending_match(conn, 11, 2, 0.35)
    assert not face_writes.add_pending_match(conn, 12, 99, 0.35)
    assert [r[0] for r in conn.execute("SELECT face_id FROM pending_matches")] == [10]


def test_a_picture_of_two_named_people_is_a_group_picture_before_anyone_has_a_folder():
    f = placement.NamedFile("L", Path("C:/lib"), 1, "x/1.jpg", {"yucca": "Yucca", "zinnia": "Zinnia"})
    _, questions = placement.classify([f], {}, {})
    assert [q.file.file_id for q in questions] == [1]
    assert placement.group_state(f, {}, {}, set()) == "waiting"
