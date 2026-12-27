"""An answer given while a sort runs stays given (2026-12-14: faces answered Yes in "Is this that
person?" came back a while later, again and again, with no message).

A sort reads every face first, matches them for a long while, then writes. A Yes, a No or a name
given in between is newer than what the sort read, so the sort must neither ask about that face
again nor give it to someone else."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from mediamind.core.faces import classify as clf
from mediamind.core.faces import sort_writes, teach
from mediamind.store.db import open_library_db
from mediamind.store.pending_repeats import open_folded
from conftest import insert

P = "fake"


def _unit(v):
    return (v / np.linalg.norm(v)).astype(np.float32)


def _face(conn, path: str, h: str, emb) -> int:
    fid = insert(conn, "INSERT INTO files (path, kind, size, mtime, content_hash, decoded_ok)"
                       " VALUES (?, 'photo', 1, 0, ?, 1)", (path, h)).lastrowid
    return insert(conn, "INSERT INTO faces (file_id, provider_id, frame_no, bbox_x1, bbox_y1, bbox_x2, bbox_y2, embedding)"
                        " VALUES (?, ?, 0, 0, 0, 100, 100, ?)", (fid, P, emb.tobytes())).lastrowid


@pytest.fixture
def folder(tmp_path: Path):
    root = tmp_path / "lib"
    root.mkdir()
    rng = np.random.default_rng(3)
    look = _unit(rng.normal(size=64))
    conn = open_library_db(root)
    known = [_face(conn, f"k{i}.jpg", f"hk{i}", _unit(look + rng.normal(scale=0.05, size=64))) for i in range(3)]
    other = [_face(conn, f"o{i}.jpg", f"ho{i}", _unit(rng.normal(size=64))) for i in range(3)]
    asked = _face(conn, "asked.jpg", "hasked", _unit(look + rng.normal(scale=0.3, size=64)))
    conn.commit()
    ana = teach.add_examples(conn, known, name="Ana")
    bea = teach.add_examples(conn, other, name="Bea")
    conn.close()
    return root, asked, ana, bea


def _answer_while_matching(monkeypatch, root: Path, answer, decision: str, person_key: str):
    """The sort's matching step, during which the user answers about `asked` on another connection."""
    real = clf.classify

    def classify(embeddings, examples, guests=frozenset(), refused=None, memory=None):
        verdicts = real(embeddings, examples, guests=guests)
        other = open_library_db(root)
        try:
            answer(other)
            other.commit()
        finally:
            other.close()
        return [clf.Verdict(person_key, 0.4, 0.1, decision) for _ in verdicts]

    monkeypatch.setattr(clf, "classify", classify)


@pytest.mark.parametrize("decision", [clf.PENDING, clf.AUTO])
def test_a_name_given_during_a_sort_is_kept(folder, monkeypatch, decision):
    root, asked, ana, bea = folder
    _answer_while_matching(monkeypatch, root, lambda c: teach.add_examples(c, [asked], person_id=ana),
                           decision, teach.name_key("Bea"))
    conn = open_library_db(root)
    teach.apply_teaching(conn, P)
    person = conn.execute("SELECT person_id FROM faces WHERE id = ?", (asked,)).fetchone()[0]
    questions = {r["face_id"] for r in conn.execute("SELECT face_id FROM pending_matches WHERE decision IS NULL")}
    asked_now = {conn.execute("SELECT face_id FROM pending_matches WHERE id = ?", (q,)).fetchone()[0]
                 for q in open_folded(conn)}
    conn.close()
    assert person == ana
    assert asked not in questions
    assert asked not in asked_now


def test_a_no_given_during_a_sort_is_kept(folder, monkeypatch):
    root, asked, ana, bea = folder
    conn = open_library_db(root)
    pm = insert(conn, "INSERT INTO pending_matches (face_id, person_id, confidence) VALUES (?, ?, 0.4)", (asked, bea)).lastrowid
    conn.commit()
    conn.close()

    def say_no(c):
        teach._say_no(c, teach._face_row(c, asked), bea)
        c.execute("UPDATE main.pending_matches SET decision = 'rejected' WHERE id = ?", (pm,))

    _answer_while_matching(monkeypatch, root, say_no, clf.PENDING, teach.name_key("Bea"))
    conn = open_library_db(root)
    teach.apply_teaching(conn, P)
    asked_now = {conn.execute("SELECT face_id, person_id FROM pending_matches WHERE id = ?", (q,)).fetchone()[0]
                 for q in open_folded(conn)}
    conn.close()
    assert asked not in asked_now


def test_a_sort_with_nothing_new_never_locks_the_index(folder):
    """2026-12-27: with other work going on, a sort kept the index locked for 16 s and every name
    given meanwhile waited for it, although the sort had nothing to save."""
    root = folder[0]
    conn = open_library_db(root)
    teach.apply_teaching(conn, P)
    other = open_library_db(root)
    other.execute("BEGIN IMMEDIATE")  # would make a sort that asks for the lock wait 30 s, then fail
    try:
        conn.execute("PRAGMA busy_timeout = 100")
        teach.apply_teaching(conn, P)
    finally:
        other.rollback()
        other.close()
        conn.close()


def test_an_answer_gets_in_while_a_long_sort_saves(folder, monkeypatch):
    """A long save lets go of the index in between, and what the user answers there is kept."""
    root, asked, ana, bea = folder
    conn = open_library_db(root)
    look = np.frombuffer(conn.execute("SELECT embedding FROM faces WHERE id = ?", (asked,)).fetchone()[0], dtype=np.float32)
    more = [_face(conn, f"m{i}.jpg", f"hm{i}", look) for i in range(4)]
    conn.commit()
    monkeypatch.setattr(clf, "classify", lambda embeddings, *a, **k: [
        clf.Verdict(teach.name_key("Bea"), 0.9, 0.1, clf.AUTO) for _ in embeddings])
    monkeypatch.setattr(sort_writes, "BATCH", 1)
    monkeypatch.setattr(sort_writes, "HOLD_S", -1)  # not 0: Windows' clock moves in steps of 16 ms
    gaps = []

    def someone_else(seconds):
        gaps.append(seconds)
        if len(gaps) == 1:
            other = open_library_db(root)
            other.execute("PRAGMA busy_timeout = 100")
            teach.add_examples(other, [more[-1]], person_id=ana)
            other.commit()
            other.close()

    monkeypatch.setattr(sort_writes.time, "sleep", someone_else)
    done = teach.apply_teaching(conn, P)
    people = {r["id"]: r["person_id"] for r in conn.execute("SELECT id, person_id FROM faces")}
    conn.close()
    assert gaps, "the sort never let go of the index"
    assert people[more[-1]] == ana
    assert [people[f] for f in (asked, *more[:-1])] == [bea] * 4 and done["attached"] == 4


def test_a_question_asked_already_stays_the_same_question(folder, monkeypatch):
    root, asked, ana, bea = folder
    score = [0.4]
    monkeypatch.setattr(clf, "classify", lambda embeddings, *a, **k: [
        clf.Verdict(teach.name_key("Bea"), score[0], 0.1, clf.PENDING) for _ in embeddings])
    conn = open_library_db(root)
    read = lambda: [tuple(r) for r in conn.execute("SELECT id, face_id, person_id, confidence FROM pending_matches")]
    assert teach.apply_teaching(conn, P)["pending"] == 1
    first = read()
    score[0] = 0.45
    assert teach.apply_teaching(conn, P)["pending"] == 1
    again = read()
    conn.close()
    assert [q[:3] for q in again] == [q[:3] for q in first] == [(first[0][0], asked, bea)]
    assert again[0][3] == 0.45
