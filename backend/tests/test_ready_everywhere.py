"""One person's ready pictures from every folder, and "Move from all folders" (Suggestions stage 2)."""

import time

from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.core.faces import teach
from mediamind.store.db import open_library_db
from test_inbox_flow import _file

ANA, BEN = [1, 0, 0, 0], [0, 1, 0, 0]


def _job(client, job_id):
    jm = client.app.state.job_manager
    for _ in range(400):
        job = jm.get(job_id)
        if job.state in ("succeeded", "failed", "cancelled"):
            return job
        time.sleep(0.05)
    raise AssertionError(job)


def _setup(client, tmp_path):
    """Ana in Wedding (2 pictures) and Party (1); Ben in Party (1). Ana's folder is outside both."""
    wedding, party, home = tmp_path / "Wedding", tmp_path / "Party", tmp_path / "Ana"
    for d in (wedding, party, home):
        d.mkdir()
    ids = {d.name: client.post("/v1/libraries", json={"path": str(d)}).json()["id"] for d in (wedding, party)}
    conn = open_library_db(wedding)
    ana = teach.add_examples(conn, [_file(conn, wedding, f"w{i}.jpg", ANA)[1] for i in range(2)], name="Ana")
    conn.close()
    conn = open_library_db(party)
    teach.add_examples(conn, [_file(conn, party, "p.jpg", ANA)[1]], name="Ana")
    teach.add_examples(conn, [_file(conn, party, "b.jpg", BEN)[1]], name="Ben")
    conn.close()
    res = client.put(f"/v1/libraries/{ids['Wedding']}/teach/people/{ana}/primary-location", json={"path": str(home)})
    assert res.status_code == 200, res.text
    return ids, wedding, party, home


def test_ready_from_every_folder_and_move_from_all(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    with TestClient(create_app()) as client:
        ids, wedding, party, home = _setup(client, tmp_path)

        ready = client.get("/v1/people/ready-everywhere").json()
        # Ben has no folder, so nothing of his is ready to move.
        assert [p["name"] for p in ready["people"]] == ["Ana"]
        ana = ready["people"][0]
        assert ana["ready"] == 3 and ana["folder"] == str(home)
        assert [(f["library_name"], f["ready"]) for f in ana["folders"]] == [("Wedding", 2), ("Party", 1)]

        # Move in one folder still takes only that folder's pictures.
        job = client.post(f"/v1/libraries/{ids['Party']}/inbox/move", json={"person": "Ana"}).json()
        assert _job(client, job["id"]).result["moved"] == 1
        assert not (party / "p.jpg").exists() and (home / "p.jpg").exists()
        assert (wedding / "w0.jpg").exists()

        ready = client.get("/v1/people/ready-everywhere").json()
        assert [(f["library_name"], f["ready"]) for f in ready["people"][0]["folders"]] == [("Wedding", 2)]

        # Move from all folders: what is left, wherever it is.
        job = client.post("/v1/people/move-everywhere", json={"person": "Ana"}).json()
        done = _job(client, job["id"])
        assert done.state == "succeeded", done.error
        assert done.result["moved"] == 2 and done.result["errors"] == []
        assert {f["library_name"]: f["moved"] for f in done.result["folders"]} == {"Wedding": 2, "Party": 0}
        assert sorted(p.name for p in home.iterdir()) == ["p.jpg", "w0.jpg", "w1.jpg"]
        assert (party / "b.jpg").exists()  # Ben stays
        assert client.get("/v1/people/ready-everywhere").json()["people"] == []


def test_move_from_all_folders_only_the_folders_shown(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    with TestClient(create_app()) as client:
        ids, wedding, party, home = _setup(client, tmp_path)
        job = client.post("/v1/people/move-everywhere", json={"person": "Ana", "library_ids": [ids["Party"]]}).json()
        assert _job(client, job["id"]).result["moved"] == 1
        assert (wedding / "w0.jpg").exists() and (wedding / "w1.jpg").exists()


def test_move_from_all_folders_needs_a_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    with TestClient(create_app()) as client:
        _setup(client, tmp_path)
        res = client.post("/v1/people/move-everywhere", json={"person": "Ben"})
        assert res.status_code == 409 and "no folder" in res.json()["detail"]
        assert client.post("/v1/people/move-everywhere", json={"person": "  "}).status_code == 422


def test_a_folder_with_nobody_named_is_not_opened_to_count(tmp_path, monkeypatch):
    """The count is the same; with the one index, a folder that holds no one named is not opened."""
    from mediamind.api.routes import ready_everywhere
    from mediamind.store.db import reads_unified

    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    with TestClient(create_app()) as client:
        _setup(client, tmp_path)
        quiet = tmp_path / "Quiet"
        quiet.mkdir()
        client.post("/v1/libraries", json={"path": str(quiet)})
        conn = open_library_db(quiet)
        _file(conn, quiet, "q.jpg", BEN)  # a face nobody named
        conn.commit()
        conn.close()
        opened = []
        real = ready_everywhere.open_library_db
        monkeypatch.setattr(ready_everywhere, "open_library_db", lambda root: (opened.append(root.name), real(root))[1])
        ready = client.get("/v1/people/ready-everywhere").json()
        assert [(f["library_name"], f["ready"]) for f in ready["people"][0]["folders"]] == [("Wedding", 2), ("Party", 1)]
        assert ("Quiet" in opened) is not reads_unified()
