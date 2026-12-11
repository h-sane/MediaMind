"""Faces of one file following the ones already known in it."""

from __future__ import annotations

import numpy as np

from mediamind.core.faces import same_file, teach
from mediamind.store.db import open_library_db
from conftest import insert


def _unit(*v) -> np.ndarray:
    x = np.zeros(8, dtype=np.float32)
    x[:len(v)] = v
    return x / np.linalg.norm(x)


def test_link_follows_a_chain_but_never_twice_in_one_frame():
    faces = np.stack([
        _unit(1),               # the user's answer: Ana
        _unit(1, 1.7),          # turned: 0.51 to the answer, joins
        _unit(0, 1),            # 0.86 to the turned one only, joins through it
        _unit(1, 0.1),          # same frame as the answer: someone else
        _unit(0, 0, 1),         # a stranger
    ])
    frames = [0, 1, 2, 0, 3]
    found = same_file.link(faces, frames, ["ana", None, None, None, None], [True, False, False, False, False])
    assert found == {1: "ana", 2: "ana"}


def test_link_leaves_a_face_between_two_people_and_a_refused_one():
    faces = np.stack([_unit(1), _unit(0, 1), _unit(1, 1), _unit(1, 0.2)])
    found = same_file.link(faces, [0, 1, 2, 3], ["ana", "bea", None, None], [True, True, False, False],
                           lambda i, person: i == 3)
    assert found == {}


def test_an_answer_files_the_rest_of_its_video(tmp_path):
    conn = open_library_db(tmp_path)
    fid = insert(conn, "INSERT INTO files (path, kind, size, mtime, content_hash, decoded_ok)"
                       " VALUES ('a.mp4', 'video', 1, 0, 'h', 1)").lastrowid

    def face(frame, emb):
        return insert(conn, "INSERT INTO faces (file_id, provider_id, frame_no, bbox_x1, bbox_y1, bbox_x2, bbox_y2,"
                            " embedding) VALUES (?, 'fake', ?, 0, 0, 100, 100, ?)", (fid, frame, emb.tobytes())).lastrowid

    clear, turned, stranger = face(0, _unit(1)), face(1, _unit(1, 1)), face(2, _unit(0, 0, 1))
    ana = teach.add_examples(conn, [clear], name="Ana")

    people = {r["id"]: r["person_id"] for r in conn.execute("SELECT id, person_id FROM faces")}
    assert people == {clear: ana, turned: ana, stranger: None}

    teach.not_person(conn, [turned])
    teach.add_examples(conn, [clear], name="Ana")
    assert conn.execute("SELECT person_id FROM faces WHERE id = ?", (turned,)).fetchone()[0] is None
