"""New files in one person's folder that show someone else (core/misplaced.py, Suggestions stage 1)."""

import time

from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.core import example_cache
from mediamind.core.faces import teach
from mediamind.store.db import open_library_db
from test_arrivals import (KESTREL, WILLOW, STRANGER, _arrive, _face, _index, _near, _picture, _pm,
                           _register)


def _job(client, job_id):
    jm = client.app.state.job_manager
    for _ in range(200):
        job = jm.get(job_id)
        if job.state in ("succeeded", "failed", "cancelled"):
            return job
        time.sleep(0.05)
    raise AssertionError(job)


def _family(client, tmp_path):
    """FAMILY (a watched destination) with Kestrel's and Willow's own folders inside."""
    family = tmp_path / "FAMILY"
    lib_id = _register(client, family)
    conn = open_library_db(family)
    ids = {}
    for name, emb, seed in (("Kestrel", KESTREL, 100), ("Willow", WILLOW, 200)):
        ex = [_face(conn, _index(conn, family, _picture(family / name.upper() / f"{name}{i}.png", seed + i)), _near(emb))
              for i in range(3)]
        ids[name] = teach.add_examples(conn, ex, name=name)
    conn.commit()
    conn.close()
    for name, pid in ids.items():
        assert client.put(f"/v1/libraries/{lib_id}/teach/people/{pid}/primary-location",
                          json={"path": str(family / name.upper())}).status_code == 200
    example_cache.refresh(client.app.state.registry, [lib_id])
    assert client.put("/v1/libraries/watch", json={"path": str(family), "watched": True, "role": "people"}).json()["faces"]
    return family, lib_id


def test_a_new_picture_of_willow_in_kestrel_s_folder_is_marked_and_can_be_moved(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        family, lib_id = _family(client, tmp_path)
        res = _arrive(client, family, lib_id, [
            ("KESTREL/willow-at-the-beach.png", [_near(WILLOW)]),       # wrong folder
            ("KESTREL/kestrel-new.png", [_near(KESTREL)]),              # right folder
            ("KESTREL/both.png", [_near(KESTREL)]),                     # group with the owner: belongs
            ("KESTREL/stranger.png", [_near(STRANGER)]),                # nobody named: nothing to say
        ])
        assert res["misplaced"] == 1

        [item] = client.get("/v1/suggestions").json()["misplaced"]
        assert (item["path"], item["owner_name"], item["names"], item["move_to"], item["library_id"]) == (
            str(family / "KESTREL" / "willow-at-the-beach.png"), "Kestrel", ["Willow"], str(family / "WILLOW"), lib_id)

        started = client.post(f"/v1/inbox/misplaced/{item['id']}/move").json()
        job = _job(client, started["job_id"])
        assert job.state == "succeeded" and job.result == {"moved": 1, "already_there": 0}
        assert (family / "WILLOW" / "willow-at-the-beach.png").exists()
        assert not (family / "KESTREL" / "willow-at-the-beach.png").exists()
        assert client.get("/v1/suggestions").json()["misplaced"] == []
        assert client.post(f"/v1/inbox/misplaced/{item['id']}/move").status_code == 404  # answered


def test_it_belongs_here_is_never_asked_again(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        family, lib_id = _family(client, tmp_path)
        _arrive(client, family, lib_id, [("KESTREL/w.png", [_near(WILLOW)])])
        [item] = client.get("/v1/suggestions").json()["misplaced"]
        assert client.post(f"/v1/inbox/misplaced/{item['id']}/keep").json() == {"status": "ok"}
        assert client.get("/v1/suggestions").json()["misplaced"] == []
        assert (family / "KESTREL" / "w.png").exists()  # nothing moved

        # The watcher sees it again (renamed in place and back, a rescan): still not asked.
        from mediamind.core import arrivals
        res = arrivals.run_batch(client.app.state.registry, lib_id, [str(family / "KESTREL" / "w.png")], "fake")
        assert res["misplaced"] == 0 and client.get("/v1/suggestions").json()["misplaced"] == []


def test_a_marked_file_that_left_by_itself_leaves_suggestions(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        family, lib_id = _family(client, tmp_path)
        _arrive(client, family, lib_id, [("KESTREL/w.png", [_near(WILLOW)])])
        (family / "KESTREL" / "w.png").rename(tmp_path / "elsewhere.png")
        assert client.get("/v1/suggestions").json()["misplaced"] == []


def test_suggestions_lists_them_per_person_s_folder_until_they_leave(tmp_path, monkeypatch):
    """The maintainer, 2026-12-14: bring "In someone else's folder" back on the new Suggestions
    page, as an entry that opens that folder and clears by itself (GET /v1/notices)."""
    from mediamind.api.routes import notices
    from mediamind.core import placement
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        family, lib_id = _family(client, tmp_path)
        _arrive(client, family, lib_id, [
            ("KESTREL/w1.png", [_near(WILLOW)]),
            ("KESTREL/w2.png", [_near(WILLOW)]),
            ("KESTREL/kestrel-new.png", [_near(KESTREL)]),
        ])
        notices.forget_all()
        got = {e["key"]: e for e in client.get("/v1/notices").json()["entries"]}
        e = got[f"misplaced:{lib_id}:kestrel"]
        assert (e["kind"], e["name"], e["folder"], e["path"], e["count"]) == (
            "misplaced", "Kestrel", str(family / "KESTREL"), str(family), 2)
        assert sorted(e["sample_paths"]) == [str(family / "KESTREL" / "w1.png"), str(family / "KESTREL" / "w2.png")]

        # One moved out in Explorer: the entry counts one; the other answered "It belongs here": gone.
        (family / "KESTREL" / "w1.png").rename(family / "WILLOW" / "w1.png")
        placement.forget_named_files()
        notices.forget_all()
        got = {e["key"]: e for e in client.get("/v1/notices").json()["entries"]}
        assert got[f"misplaced:{lib_id}:kestrel"]["count"] == 1
        [item] = [i for i in client.get("/v1/suggestions").json()["misplaced"] if i["path"].endswith("w2.png")]
        assert client.post(f"/v1/inbox/misplaced/{item['id']}/keep").json() == {"status": "ok"}
        got = {e["key"]: e for e in client.get("/v1/notices").json()["entries"]}
        assert f"misplaced:{lib_id}:kestrel" not in got
