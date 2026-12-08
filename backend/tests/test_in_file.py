"""Faces of one file, and records about a face staying with their video frame."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from mediamind.core.faces import teach
from mediamind.core.faces.in_file import faces_in_file
from mediamind.store import face_assignments, frame_backfill
from mediamind.store.db import library_db_path, open_db, open_library_db
from mediamind.store.persons import upsert_file

BOX = (10.0, 10.0, 110.0, 110.0)


def _vec(i: int) -> np.ndarray:
    v = np.zeros(8, dtype=np.float32)
    v[i] = 1.0
    return v


def _face(conn, file_id, frame_no, look, person_id=None) -> int:
    return conn.execute(
        "INSERT INTO faces (file_id, provider_id, frame_no, bbox_x1, bbox_y1, bbox_x2, bbox_y2, embedding, person_id)"
        " VALUES (?, 'fake', ?, ?, ?, ?, ?, ?, ?)", (file_id, frame_no, *BOX, _vec(look).tobytes(), person_id)).lastrowid


def _video(tmp_path: Path):
    conn = open_db(library_db_path(tmp_path))
    return conn, upsert_file(conn, "a.mp4", "video", 100, 0.0, "hash-a", True)


def test_one_entry_per_person_asked_first_with_its_moment(tmp_path: Path):
    conn, fid = _video(tmp_path)
    ana = conn.execute("INSERT INTO persons (auto_label, name, provider_id) VALUES ('P1', 'Ana', 'fake')").lastrowid
    _face(conn, fid, 0, look=0, person_id=ana)
    _face(conn, fid, 3, look=0, person_id=ana)  # same name, looks alike: one entry
    asked = _face(conn, fid, 9, look=2)
    again = _face(conn, fid, 6, look=2)         # the asked face in another frame
    _face(conn, fid, 9, look=3)

    out = faces_in_file(conn, asked)["faces"]

    assert [f["name"] for f in out] == [None, None, "Ana"]
    assert out[0]["asked"] and out[0]["face_ids"] == [asked, again] and out[0]["at"] == 1.0
    assert len(out[2]["face_ids"]) == 2


def test_naming_one_frame_leaves_the_other_person_in_that_spot_alone(tmp_path: Path):
    conn, fid = _video(tmp_path)
    first = _face(conn, fid, 0, look=0)
    second = _face(conn, fid, 5, look=1)

    ana = teach.add_examples(conn, [first], name="Ana")
    bea = teach.add_examples(conn, [second], name="Bea")

    assert {(e.face_id, e.person_id) for e in teach.library_examples(conn, "fake")} == {(first, ana), (second, bea)}


def test_backfill_ties_an_old_record_to_its_frame(tmp_path: Path):
    conn, _ = _video(tmp_path)
    ana = conn.execute("INSERT INTO persons (auto_label, name, provider_id) VALUES ('P1', 'Ana', 'fake')").lastrowid
    for frame_no, look in ((0, 0), (4, 0), (7, 1)):  # Ana twice, then someone else in her spot
        box = BOX if frame_no == 0 else (12.0, 10.0, 112.0, 110.0)
        conn.execute(
            "INSERT INTO embeddings (content_hash, provider_id, vector, dim, frame_no, bbox_x1, bbox_y1, bbox_x2, bbox_y2)"
            " VALUES ('hash-a', 'fake', ?, 8, ?, ?, ?, ?, ?)", (_vec(look).tobytes(), frame_no, *box))
    face_assignments.record_assignment(conn, "hash-a", "fake", BOX, ana, source="user")

    frame_backfill.migrate(conn)

    assert sorted(a.frame_no for a in face_assignments.assignments_for(conn, "hash-a", "fake")) == [0, 4]


def test_a_sort_ties_a_record_saved_without_a_frame(tmp_path: Path):
    conn, fid = _video(tmp_path)
    ana = conn.execute("INSERT INTO persons (auto_label, name, provider_id) VALUES ('P1', 'Ana', 'fake')").lastrowid
    for frame_no, look in ((0, 0), (7, 1)):
        _face(conn, fid, frame_no, look, person_id=ana if frame_no == 0 else None)
        conn.execute(
            "INSERT INTO embeddings (content_hash, provider_id, vector, dim, frame_no, bbox_x1, bbox_y1, bbox_x2, bbox_y2)"
            " VALUES ('hash-a', 'fake', ?, 8, ?, ?, ?, ?, ?)", (_vec(look).tobytes(), frame_no, *BOX))
    face_assignments.record_assignment(conn, "hash-a", "fake", BOX, ana, source="user")  # as stable would

    teach.apply_teaching(conn, "fake")

    assert [a.frame_no for a in face_assignments.assignments_for(conn, "hash-a", "fake") if a.source == "user"] == [0]


def test_in_file_route_gives_the_fields_the_app_reads(tmp_path: Path, monkeypatch):
    from fastapi.testclient import TestClient

    from mediamind.api.app import create_app

    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    folder = tmp_path / "videos"
    folder.mkdir()
    with TestClient(create_app()) as client:
        library = client.post("/v1/libraries", json={"path": str(folder)}).json()["id"]
        conn = open_library_db(folder)
        fid = upsert_file(conn, "a.mp4", "video", 100, 0.0, "hash-a", True)
        face = _face(conn, fid, 9, look=0)
        conn.commit()
        conn.close()

        out = client.get(f"/v1/libraries/{library}/teach/faces/{face}/in-file").json()
        assert out["kind"] == "video"
        assert {k: out["faces"][0][k] for k in ("face_id", "face_ids", "name", "at", "background", "asked")} == {
            "face_id": face, "face_ids": [face], "name": None, "at": 1.0, "background": False, "asked": True}
        assert client.get(f"/v1/libraries/{library}/teach/faces/{face + 1}/in-file").status_code == 404
        by_path = client.get("/v1/faces/in-file", params={"path": str(folder / "a.mp4")}).json()
        assert (by_path["library_id"], by_path["faces"][0]["face_id"]) == (library, face)
        assert client.get("/v1/faces/in-file", params={"path": str(folder / "b.mp4")}).json()["faces"] == []


def test_a_wrongly_named_face_stands_apart_from_the_real_one(tmp_path: Path):
    conn, fid = _video(tmp_path)
    ana = conn.execute("INSERT INTO persons (auto_label, name, provider_id) VALUES ('P1', 'Ana', 'fake')").lastrowid
    _face(conn, fid, 0, look=0, person_id=ana)
    wrong = _face(conn, fid, 5, look=1, person_id=ana)

    assert [wrong] in [f["face_ids"] for f in faces_in_file(conn, wrong)["faces"]]
    assert len(faces_in_file(conn, wrong)["faces"]) == 2


def test_a_correction_sticks(tmp_path: Path):
    conn, fid = _video(tmp_path)
    teach_face = _face(conn, upsert_file(conn, "b.jpg", "photo", 1, 0.0, "hash-b", True), 0, look=0)
    ana = teach.add_examples(conn, [teach_face], name="Ana")
    seen, again = _face(conn, fid, 0, look=0), _face(conn, fid, 4, look=0)
    teach.apply_teaching(conn, "fake")  # both frames are filed under Ana by the sort
    who = lambda: [conn.execute("SELECT person_id FROM faces WHERE id = ?", (f,)).fetchone()[0] for f in (seen, again)]
    assert who() == [ana, ana]

    assert teach.not_person(conn, [seen]) == [seen, again]
    teach.apply_teaching(conn, "fake")
    assert who() == [None, None]

    bea = teach.add_examples(conn, [seen], name="Bea")
    teach.remove_examples(conn, [seen])
    teach.apply_teaching(conn, "fake")
    assert ana not in who()

    teach.add_examples(conn, [seen], person_id=ana)  # he changes his mind: the No is taken back
    teach.remove_examples(conn, [seen])
    teach.apply_teaching(conn, "fake")
    assert who()[0] == ana and bea
