"""It's someone else: every named person to pick from, and the closest ones for a face."""

import numpy as np

from mediamind.core.faces import pick, teach
from mediamind.store.db import open_library_db
from conftest import insert

P = "fake"


def _unit(v):
    return (v / np.linalg.norm(v)).astype(np.float32)


def _file(conn, name):
    return insert(conn, 
        "INSERT INTO files (path, kind, size, mtime, content_hash, decoded_ok) VALUES (?, 'image', 1, 0, ?, 1)",
        (f"A/{name}.jpg", f"h-{name}")).lastrowid


def _face(conn, file_id, emb, x=0, person_id=None):
    return insert(conn, 
        "INSERT INTO faces (file_id, provider_id, bbox_x1, bbox_y1, bbox_x2, bbox_y2, embedding, person_id)"
        " VALUES (?, ?, ?, 0, ?, 100, ?, ?)", (file_id, P, x, x + 100, emb.tobytes(), person_id)).lastrowid


def _examples(conn, name, centre, rng, n=3):
    faces = [_face(conn, _file(conn, f"{name}{i}"), _unit(centre + rng.normal(scale=0.05, size=64))) for i in range(n)]
    return teach.add_examples(conn, faces, name=name)


def test_closest_ranks_by_the_sorts_score_and_leaves_out_excluded_names():
    rng = np.random.default_rng(1)
    a, b, c = (_unit(rng.normal(size=64)) for _ in range(3))
    pool = {"a": [a, _unit(a + 0.1 * b)], "b": [b], "c": [c], "empty": []}
    face = _unit(a + 0.5 * b)
    assert [k for k, _ in pick.closest(face, pool, set(), 5)] == ["a", "b", "c"]
    assert [k for k, _ in pick.closest(face, pool, {"a"}, 1)] == ["b"]
    assert pick.closest(face, {}, set(), 5) == []


def test_everyone_lists_each_name_once_under_the_folder_that_holds_most_of_them(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_INDEX", "folders")  # the grouping, fed rows by hand
    from mediamind.store import global_people as gp_store

    gp = gp_store.open_global_db(tmp_path / "gp.sqlite3")
    emb = np.zeros(4, np.float32).tobytes()
    rows = [("orbit", "nettle", "Nettle")] * 3 + [("comet", "nettle", "Nettle")] \
        + [("inbox", "yarrow", "Yarrow")] * 5 + [("comet", "yarrow", "Yarrow")] + [("gone", "lantern", "Lantern")]
    gp.executemany("INSERT INTO example_cache (library_id, provider_id, name_key, name, embedding) VALUES (?, ?, ?, ?, ?)",
                   [(lib, P, key, name, emb) for lib, key, name in rows])
    # Named in the People view only: a global person linked to a folder, no examples anywhere.
    jasper = gp_store.create_global_person(gp, "  Jasper ")
    gp_store.link(gp, jasper, "actress", 7, P)
    gp_store.create_global_person(gp, "Nettle")
    gp.commit()

    got = {p.name: p.group_library_id for p in pick.everyone(gp, {"orbit", "comet", "inbox", "actress"}, {"inbox"})}
    # Lantern's only folder is no longer registered, so she is gone; Yarrow's inbox examples don't make
    # it her folder.
    assert got == {"Jasper": "actress", "Nettle": "orbit", "Yarrow": "comet"}


def test_closest_and_names_routes(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from mediamind.api.app import create_app
    from mediamind.core import example_cache
    from mediamind.store import global_people as gp_store

    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    here, there = tmp_path / "ORBIT", tmp_path / "COMET"
    here.mkdir(); there.mkdir()
    rng = np.random.default_rng(2)
    nettle, moss, sorrel, yarrow, lantern = (_unit(rng.normal(size=64)) for _ in range(5))
    with TestClient(create_app()) as client:
        here_id = client.post("/v1/libraries", json={"path": str(here)}).json()["id"]
        there_id = client.post("/v1/libraries", json={"path": str(there)}).json()["id"]

        c2 = open_library_db(there)
        _examples(c2, "Yarrow", yarrow, rng)
        _examples(c2, "Lantern", lantern, rng)
        c2.commit()

        c1 = open_library_db(here)
        nettle_id = _examples(c1, "Nettle", nettle, rng)
        moss_id = _examples(c1, "Moss", moss, rng)
        sorrel_id = _examples(c1, "Sorrel", sorrel, rng)
        # The question: Nettle? It looks a bit like Yarrow, less like Lantern. Moss was already said No
        # to for this face, and Sorrel is the other face in the same picture.
        pic = _file(c1, "question")
        q = _face(c1, pic, _unit(nettle + 0.6 * yarrow + 0.3 * lantern))
        _face(c1, pic, _unit(sorrel + rng.normal(scale=0.05, size=64)), x=200, person_id=sorrel_id)
        insert(c1, "INSERT INTO pending_matches (face_id, person_id, confidence, decision) VALUES (?, ?, 0.4, NULL)",
                   (q, nettle_id))
        insert(c1, "INSERT INTO pending_matches (face_id, person_id, confidence, decision) VALUES (?, ?, 0.4, 'rejected')",
                   (q, moss_id))
        c1.commit()

        gp = gp_store.open_global_db()
        example_cache.refresh_library(gp, here_id, c1)
        example_cache.refresh_library(gp, there_id, c2)
        gp_store.link(gp, gp_store.create_global_person(gp, "Jasper"), there_id, 99, P)
        gp.commit(); gp.close()
        c1.close(); c2.close()

        got = client.get(f"/v1/libraries/{here_id}/teach/closest", params={"face_id": q}).json()
        assert [g["name"] for g in got] == ["Yarrow", "Lantern"]
        assert all(g["person_id"] is None for g in got)            # not people of ORBIT yet
        assert client.get(f"/v1/libraries/{here_id}/teach/closest", params={"face_id": 999}).status_code == 404

        # The person left out is the one the file's faces are asked about; after a No nobody is, and
        # they stay out of the closest.
        def asked() -> dict:
            return next(f for f in client.get(f"/v1/libraries/{here_id}/teach/faces/{q}/in-file").json()["faces"]
                        if f["face_id"] == q)
        assert asked()["maybe"] == {"person_id": nettle_id, "name": "Nettle"}
        assert client.post(f"/v1/libraries/{here_id}/teach/examples/remove",
                           json={"face_ids": [q], "not_them": True, "person_id": nettle_id}).json()["removed"] == 1
        assert asked()["maybe"] is None and asked()["name"] is None
        got = client.get(f"/v1/libraries/{here_id}/teach/closest", params={"face_id": q}).json()
        assert "Nettle" not in [g["name"] for g in got]

        names = {n["name"]: (n["person_id"], n["group"]) for n in client.get(f"/v1/libraries/{here_id}/teach/names").json()}
        assert names == {
            "Jasper": (None, "COMET"), "Lantern": (None, "COMET"), "Moss": (moss_id, "ORBIT"),
            "Nettle": (nettle_id, "ORBIT"), "Sorrel": (sorrel_id, "ORBIT"), "Yarrow": (None, "COMET"),
        }
