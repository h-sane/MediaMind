"""Needs your check never asks the same question twice: any answer on one frame of a file
settles that file for the suggested person, including "It's someone else" and naming someone
new (2026-10-04: a video kept coming back as "Kestrel?" after its first frame was given to
another person)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.core.faces import teach
from mediamind.store.db import open_library_db
from mediamind.store.pending_repeats import open_folded

P = "fake"


def _unit(v):
    return (v / np.linalg.norm(v)).astype(np.float32)


def _video_with_three_frames(conn, kestrel_id: int):
    """One video: two near-identical frames of one face and a third, unlike them (a profile),
    all suggested as Kestrel. The third isn't folded into the first, so it waits behind it."""
    rng = np.random.default_rng(7)
    face = _unit(rng.normal(size=64))
    profile = _unit(rng.normal(size=64))
    fid = conn.execute(
        "INSERT INTO files (path, kind, size, mtime, content_hash, decoded_ok) VALUES ('v.mp4', 'video', 1, 0, 'hv', 1)"
    ).lastrowid
    faces = []
    for frame, (emb, x) in enumerate([(face, 0), (_unit(face + rng.normal(scale=0.02, size=64)), 5), (profile, 40)]):
        faces.append(conn.execute(
            "INSERT INTO faces (file_id, provider_id, frame_no, bbox_x1, bbox_y1, bbox_x2, bbox_y2, embedding)"
            " VALUES (?, ?, ?, ?, 0, ?, 100, ?)", (fid, P, frame, x, x + 100, emb.tobytes())).lastrowid)
    pending = [conn.execute("INSERT INTO pending_matches (face_id, person_id, confidence) VALUES (?, ?, ?)",
                            (f, kestrel_id, c)).lastrowid for f, c in zip(faces, (0.8, 0.79, 0.7))]
    conn.commit()
    return faces, pending


def _person(conn, name):
    return conn.execute("INSERT INTO persons (auto_label, name, provider_id) VALUES (?, ?, ?)",
                        (f"Person_{name}", name, P)).lastrowid


@pytest.fixture
def lib(tmp_path: Path):
    root = tmp_path / "lib"
    root.mkdir()
    return root


def test_the_folding_still_asks_once_per_file(lib):
    conn = open_library_db(lib)
    kestrel = _person(conn, "Kestrel")
    faces, pending = _video_with_three_frames(conn, kestrel)
    asked = open_folded(conn)
    assert list(asked) == [pending[0]]          # one question for the video
    assert asked[pending[0]] == [pending[1]]    # the near-identical frame goes with it


def test_someone_else_settles_the_file_for_the_suggested_person(lib, tmp_path, monkeypatch):
    conn = open_library_db(lib)
    kestrel, willow = _person(conn, "Kestrel"), _person(conn, "Willow")
    faces, pending = _video_with_three_frames(conn, kestrel)
    conn.close()

    with TestClient(create_app()) as client:
        lib_id = client.post("/v1/libraries", json={"path": str(lib)}).json()["id"]
        r = client.post(f"/v1/libraries/{lib_id}/pending/decisions", json={"decisions": [
            {"pending_id": pending[0], "decision": "confirmed", "reassign_to_person_id": willow}]})
        assert r.status_code == 200
        assert client.get(f"/v1/libraries/{lib_id}/pending").json() == []


def test_naming_someone_new_settles_the_file_for_the_suggested_person(lib):
    conn = open_library_db(lib)
    kestrel = _person(conn, "Kestrel")
    faces, pending = _video_with_three_frames(conn, kestrel)
    teach.add_examples(conn, faces[:2], name="Nimbus")
    assert open_folded(conn) == {}


def test_a_no_still_settles_the_file(lib):
    conn = open_library_db(lib)
    kestrel = _person(conn, "Kestrel")
    faces, pending = _video_with_three_frames(conn, kestrel)
    from mediamind.store import rejected_matches
    rejected_matches.record(conn, "hv", P, (0, 0, 100, 100), kestrel)
    conn.execute("UPDATE pending_matches SET decision = 'rejected' WHERE id IN (?, ?)", pending[:2])
    conn.commit()
    assert open_folded(conn) == {}


def test_an_answer_lands_after_a_re_sort_replaced_its_question(lib):
    """A re-sort (after a new name, say) deletes the open questions and asks them again under
    new ids. The queue on screen still holds the old ids; an answer sent with one used to be
    skipped without a word."""
    conn = open_library_db(lib)
    kestrel, willow = _person(conn, "Kestrel"), _person(conn, "Willow")
    faces, pending = _video_with_three_frames(conn, kestrel)
    conn.execute("DELETE FROM pending_matches")
    # Ids are reused: the old id of the first frame's question now belongs to the profile frame.
    other = conn.execute("INSERT INTO pending_matches (face_id, person_id, confidence) VALUES (?, ?, 0.7)",
                         (faces[2], willow)).lastrowid
    assert other == pending[0]
    renewed = conn.execute("INSERT INTO pending_matches (face_id, person_id, confidence) VALUES (?, ?, 0.8)",
                           (faces[0], kestrel)).lastrowid
    conn.commit()
    conn.close()

    with TestClient(create_app()) as client:
        lib_id = client.post("/v1/libraries", json={"path": str(lib)}).json()["id"]
        r = client.post(f"/v1/libraries/{lib_id}/pending/decisions", json={"decisions": [
            {"pending_id": pending[0], "decision": "confirmed", "face_id": faces[0], "person_id": kestrel}]})
        assert r.json()["updated"] == 1
        # And a No for a face whose question is gone altogether still counts.
        r = client.post(f"/v1/libraries/{lib_id}/pending/decisions", json={"decisions": [
            {"pending_id": 9999, "decision": "rejected", "face_id": faces[1], "person_id": willow}]})
        assert r.json()["updated"] == 1

    conn = open_library_db(lib)
    assert conn.execute("SELECT person_id FROM faces WHERE id = ?", (faces[0],)).fetchone()[0] == kestrel
    assert conn.execute("SELECT decision FROM pending_matches WHERE id = ?", (renewed,)).fetchone()[0] == "confirmed"
    assert conn.execute("SELECT decision FROM pending_matches WHERE id = ?", (other,)).fetchone()[0] is None
    assert conn.execute("SELECT person_id FROM faces WHERE id = ?", (faces[2],)).fetchone()[0] is None
    assert conn.execute("SELECT COUNT(*) FROM rejected_matches WHERE person_id = ?", (willow,)).fetchone()[0] == 1


def test_a_reused_id_for_the_same_face_but_another_person_is_not_confirmed(lib):
    """The old "Kestrel?" id now asks the same face "Willow?": a Yes to Kestrel must not say Willow."""
    conn = open_library_db(lib)
    kestrel, willow = _person(conn, "Kestrel"), _person(conn, "Willow")
    faces, pending = _video_with_three_frames(conn, kestrel)
    conn.execute("DELETE FROM pending_matches")
    reused = conn.execute("INSERT INTO pending_matches (face_id, person_id, confidence) VALUES (?, ?, 0.8)",
                          (faces[0], willow)).lastrowid
    assert reused == pending[0]
    conn.commit()
    conn.close()

    with TestClient(create_app()) as client:
        lib_id = client.post("/v1/libraries", json={"path": str(lib)}).json()["id"]
        client.post(f"/v1/libraries/{lib_id}/pending/decisions", json={"decisions": [
            {"pending_id": pending[0], "decision": "confirmed", "face_id": faces[0], "person_id": kestrel}]})

    conn = open_library_db(lib)
    assert conn.execute("SELECT person_id FROM faces WHERE id = ?", (faces[0],)).fetchone()[0] == kestrel
    assert conn.execute("SELECT decision FROM pending_matches WHERE id = ?", (reused,)).fetchone()[0] is None
