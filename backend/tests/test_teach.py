"""Teach who's who: examples, pooled sorting, lookalike review, idempotence."""

import numpy as np

from mediamind.core.faces import teach
from mediamind.store.db import open_library_db

P = "fake"


def _unit(v):
    return (v / np.linalg.norm(v)).astype(np.float32)


def _add_face(conn, n, emb, person_id=None):
    fid = conn.execute(
        "INSERT INTO files (path, kind, size, mtime, content_hash, decoded_ok) VALUES (?, 'image', 1, 0, ?, 1)",
        (f"A/{n}.jpg", f"h{n}")).lastrowid
    return conn.execute(
        "INSERT INTO faces (file_id, provider_id, bbox_x1, bbox_y1, bbox_x2, bbox_y2, embedding, person_id)"
        " VALUES (?, ?, 0, 0, 100, 100, ?, ?)", (fid, P, emb.tobytes(), person_id)).lastrowid


def test_teach_sorts_pools_and_sends_lookalikes_to_review(tmp_path):
    rng = np.random.default_rng(1)
    a, b = _unit(rng.normal(size=64)), _unit(rng.normal(size=64))
    near = lambda c: _unit(c + rng.normal(scale=0.05, size=64))

    (tmp_path / "lib1").mkdir(); (tmp_path / "lib2").mkdir()
    c1 = open_library_db(tmp_path / "lib1")
    ex_a = [_add_face(c1, i, near(a)) for i in range(3)]
    ex_b = [_add_face(c1, 10 + i, near(b)) for i in range(3)]
    teach.add_examples(c1, ex_a, name="Kestrel")
    teach.add_examples(c1, ex_b, name=" willow ")
    assert len(teach.library_examples(c1, P)) == 6
    blob = c1.execute("INSERT INTO persons (auto_label, provider_id) VALUES ('Person_009', ?)", (P,)).lastrowid
    fa = _add_face(c1, 20, near(a), person_id=blob)
    look = _add_face(c1, 21, _unit(a + b), person_id=blob)
    c1.commit()

    res = teach.apply_teaching(c1, P)
    names = {r["id"]: r["name"] for r in c1.execute("SELECT id, name FROM persons")}
    person_of = lambda f: names.get(c1.execute("SELECT person_id FROM faces WHERE id=?", (f,)).fetchone()[0])
    assert person_of(fa) == "Kestrel"
    assert person_of(look) != "Kestrel" and person_of(look) != "willow"   # never silently glued
    assert c1.execute("SELECT COUNT(*) FROM pending_matches WHERE face_id=?", (look,)).fetchone()[0] == 1
    assert res["attached"] == 1
    assert teach.apply_teaching(c1, P)["attached"] == 0                  # idempotent

    # Another library (e.g. watched Downloads) recognises Kestrel from lib1's examples.
    c2 = open_library_db(tmp_path / "lib2")
    new = _add_face(c2, 1, near(a)); c2.commit()
    foreign, display = teach.pool_foreign_examples([lambda: open_library_db(tmp_path / "lib1")], P)
    teach.apply_teaching(c2, P, foreign, display)
    row = c2.execute("SELECT p.name FROM faces f JOIN persons p ON p.id=f.person_id WHERE f.id=?", (new,)).fetchone()
    assert row["name"] == "Kestrel"

    teach.remove_examples(c1, ex_a[:1])
    assert len(teach.library_examples(c1, P)) == 5


def test_frame_endpoint_returns_whole_picture_with_face(tmp_path, monkeypatch):
    import cv2
    from fastapi.testclient import TestClient

    from mediamind.api.app import create_app

    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    lib = tmp_path / "lib"; lib.mkdir()
    cv2.imwrite(str(lib / "a.jpg"), np.full((300, 400, 3), 128, np.uint8))
    with TestClient(create_app()) as client:
        lib_id = client.post("/v1/libraries", json={"path": str(lib)}).json()["id"]
        conn = open_library_db(lib)
        fid = conn.execute(
            "INSERT INTO files (path, kind, size, mtime, content_hash, decoded_ok) VALUES ('a.jpg', 'image', 1, 0, 'h', 1)").lastrowid
        face = conn.execute(
            "INSERT INTO faces (file_id, provider_id, bbox_x1, bbox_y1, bbox_x2, bbox_y2, embedding)"
            " VALUES (?, ?, 50, 50, 150, 150, ?)", (fid, P, np.zeros(4, np.float32).tobytes())).lastrowid
        conn.commit(); conn.close()

        res = client.get(f"/v1/libraries/{lib_id}/teach/faces/{face}/frame?size=512")
        assert res.status_code == 200 and res.headers["content-type"] == "image/jpeg"
        img = cv2.imdecode(np.frombuffer(res.content, np.uint8), cv2.IMREAD_COLOR)
        assert img.shape[:2] == (300, 400)            # whole frame, not a crop (already under 512)
        assert client.get(f"/v1/libraries/{lib_id}/teach/faces/999/frame").status_code == 404


def test_people_in_a_few_pictures_are_guests_until_the_user_says_otherwise(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from mediamind.api.app import create_app

    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    lib = tmp_path / "lib"; lib.mkdir()
    rng = np.random.default_rng(2)
    with TestClient(create_app()) as client:
        lib_id = client.post("/v1/libraries", json={"path": str(lib)}).json()["id"]
        conn = open_library_db(lib)
        conn.execute("INSERT INTO scans (id, type, state, finished_at) VALUES ('s', 'faces', 'done', 1)")
        kestrel = teach.add_examples(conn, [_add_face(conn, i, _unit(rng.normal(size=64))) for i in range(40)], name="Kestrel")
        # Yucca came in by sorting against another folder's examples: a person here, no example here.
        yucca = conn.execute("INSERT INTO persons (auto_label, name, provider_id) VALUES ('Person_002', 'Yucca', ?)", (P,)).lastrowid
        _add_face(conn, 100, _unit(rng.normal(size=64)), person_id=yucca)
        teach.add_examples(conn, [_add_face(conn, 200, _unit(rng.normal(size=64)))], name="Yarrow")
        conn.commit()
        conn.close()

        def guests():
            return {p["name"]: p["guest"] for p in client.get(f"/v1/libraries/{lib_id}/teach/people").json()}

        # 1 file against Kestrel's 40; Yarrow has as few, but was named here a moment ago.
        assert guests() == {"Kestrel": False, "Yucca": True, "Yarrow": False}
        url = f"/v1/libraries/{lib_id}/teach/people/{yucca}/membership"
        assert client.put(url, json={"membership": "member"}).status_code == 200
        assert guests()["Yucca"] is False                     # the switch wins over the file count
        client.put(f"/v1/libraries/{lib_id}/teach/people/{kestrel}/membership", json={"membership": "guest"})
        assert guests()["Kestrel"] is True
        client.put(url, json={"membership": None})
        assert guests()["Yucca"] is True                      # back to automatic
        assert client.put(f"/v1/libraries/{lib_id}/teach/people/999/membership", json={"membership": "guest"}).status_code == 404
