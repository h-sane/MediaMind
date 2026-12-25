"""What the matching learns from: how sure it must be of someone it knows from few looks, faces the
user refused as counter-examples, and faces kept out of the examples (docs/PEOPLE_TAB_V4_DESIGN.md)."""

from contextlib import closing

import numpy as np
import pytest

from mediamind.core.faces import teach
from mediamind.store import face_assignments, face_writes
from mediamind.store.db import open_library_db

from test_teach import P, _add_face, _person_of, _video_frames

AXES = np.eye(64, dtype=np.float32)
MAPLE, OTHER = AXES[0], AXES[20]


def _like(who, how_much: float, own: int):
    """A face exactly `how_much` like `who`; two with different `own` share nothing else."""
    return (who * how_much + AXES[own] * (1 - how_much ** 2) ** 0.5).astype(np.float32)


@pytest.fixture
def conn(tmp_path):
    (tmp_path / "orbit").mkdir()
    with closing(open_library_db(tmp_path / "orbit")) as c:
        yield c


def _asked(conn) -> set[int]:
    return {r["face_id"] for r in conn.execute("SELECT face_id FROM pending_matches WHERE decision IS NULL")}


def _name(conn, faces, name="Maple"):
    return teach.add_examples(conn, faces, name=name)


def test_someone_known_from_one_look_is_asked_about_where_three_looks_would_file(conn):
    _name(conn, [_add_face(conn, 1, _like(MAPLE, 0.99, 1)), _add_face(conn, 2, _like(MAPLE, 0.99, 2))])
    so_so, close = _add_face(conn, 10, _like(MAPLE, 0.46, 3)), _add_face(conn, 11, _like(MAPLE, 0.6, 4))
    frames = _video_frames(conn, "v", [_like(MAPLE, 0.42, 5), _like(MAPLE, 0.42, 6)])
    conn.commit()
    teach.apply_teaching(conn, P)
    assert [_person_of(conn, f) for f in (so_so, close, *frames)] == [None, "Maple", None, None]
    assert _asked(conn) == {so_so, *frames}
    # Two more looks of her: the same face is now close enough.
    _name(conn, [_add_face(conn, 3 + i, _like(MAPLE, 0.68, 7 + i)) for i in range(3)])
    teach.apply_teaching(conn, P)
    assert _person_of(conn, so_so) == "Maple"


def test_a_face_like_one_already_refused_is_not_asked_about_again(conn):
    pid = _name(conn, [_add_face(conn, i, _like(MAPLE, 0.7, 1 + i)) for i in range(3)])
    blurry = _like(MAPLE, 0.5, 10)
    first, again = _add_face(conn, 10, blurry), _add_face(conn, 11, _like(blurry, 0.9, 11))
    conn.commit()
    teach.apply_teaching(conn, P)
    assert {first, again} <= _asked(conn)
    face_writes.set_face_person(conn, first, pid)
    teach.not_person(conn, [first])               # "not her", about the first one only
    teach.apply_teaching(conn, P)
    assert _asked(conn) == set() and _person_of(conn, again) is None


def test_a_face_left_out_of_the_examples_keeps_its_name_and_teaches_nothing(conn):
    good = [_add_face(conn, i, _like(MAPLE, 0.7, 1 + i)) for i in range(3)]
    covered = _add_face(conn, 5, OTHER)            # named Maple by hand, but useless to learn from
    pid = _name(conn, [*good, covered])
    like_it = _add_face(conn, 10, _like(OTHER, 0.95, 21))
    conn.commit()
    teach.apply_teaching(conn, P)
    assert _asked(conn) == {like_it}

    row = {r["id"]: r for r in teach._faces_with_hash(conn, P)}[covered]
    box = (row["bbox_x1"], row["bbox_y1"], row["bbox_x2"], row["bbox_y2"])

    def answer():
        return face_assignments.find_assignment(
            face_assignments.assignments_for(conn, row["content_hash"], P), box, row["frame_no"])

    face_assignments.set_learn(conn, [answer().id], False)
    conn.commit()
    teach.apply_teaching(conn, P)
    assert _person_of(conn, covered) == "Maple"    # his answer stands
    assert _person_of(conn, like_it) is None and _asked(conn) == set()
    # A rescan finds the face a few pixels off and records it again: still left out. Another
    # name for it is a new answer.
    moved = tuple(v + 3 for v in box)
    face_assignments.record_assignment(conn, row["content_hash"], P, moved, pid, "user", frame_no=row["frame_no"])
    assert not answer().learn
    face_assignments.record_assignment(conn, row["content_hash"], P, box, _name(conn, [like_it], "Sorrel"), "user",
                                       frame_no=row["frame_no"])
    assert answer().learn


def test_with_every_example_left_out_nothing_stays_filed_from_them(conn):
    only = _add_face(conn, 1, MAPLE)
    _name(conn, [only])
    filed = _add_face(conn, 2, _like(MAPLE, 0.8, 1))
    conn.commit()
    teach.apply_teaching(conn, P)
    assert _person_of(conn, filed) == "Maple"
    a, = face_assignments.assignments_for(conn, "h1", P)
    face_assignments.set_learn(conn, [a.id], False)
    conn.commit()
    teach.apply_teaching(conn, P)
    assert (_person_of(conn, only), _person_of(conn, filed)) == ("Maple", None)
