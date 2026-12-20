"""People folders: counts, primary folder by name, moving, group pictures, auto-filing."""

import time
from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.core.faces import teach
from mediamind.core.hashing import hash_file
from mediamind.store import rejected_matches
from mediamind.store.db import open_library_db
from conftest import insert

P = "fake"


def _file(conn, root, rel, kind="image"):
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_bytes(rel.encode())
    return insert(conn, "INSERT INTO files (path, kind, size, mtime, content_hash, decoded_ok) VALUES (?, ?, 1, 0, ?, 1)",
                        (rel, kind, "h" + rel)).lastrowid


def _face(conn, fid, x=0, emb=None):
    emb = np.ones(4, np.float32) if emb is None else np.asarray(emb, np.float32)
    return insert(conn, "INSERT INTO faces (file_id, provider_id, bbox_x1, bbox_y1, bbox_x2, bbox_y2, embedding)"
                        " VALUES (?, ?, ?, 0, ?, 100, ?)", (fid, P, x, x + 100, emb.tobytes())).lastrowid


def test_people_folders_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    prism, downloads = tmp_path / "PRISM", tmp_path / "Downloads"
    prism.mkdir(); downloads.mkdir()
    with TestClient(create_app()) as client:
        a_id = client.post("/v1/libraries", json={"path": str(prism)}).json()["id"]
        d_id = client.post("/v1/libraries", json={"path": str(downloads)}).json()["id"]
        conn = open_library_db(prism)
        solo = [_file(conn, prism, f"{i}.jpg") for i in range(3)]
        group = _file(conn, prism, "group.jpg")
        stranger = _file(conn, prism, "stranger.jpg")
        _file(conn, prism, "landscape.jpg")
        kestrel = teach.add_examples(conn, [_face(conn, f) for f in solo], name="Kestrel")
        teach.add_examples(conn, [_face(conn, group)], name="Kestrel")
        willow = teach.add_examples(conn, [_face(conn, group, 200)], name="Willow")
        _face(conn, stranger)
        conn.commit()
        conn.close()

        assert client.get(f"/v1/libraries/{a_id}/teach/stats").json().items() >= {"total": 6, "sorted": 4, "unsorted": 1, "no_faces": 1}.items()
        assert [f["path"] for f in client.get(f"/v1/libraries/{a_id}/teach/no-faces").json()] == ["landscape.jpg"]

        (prism / "KESTREL").mkdir(); (prism / "WILLOW").mkdir()
        for pid, folder in ((kestrel, "KESTREL"), (willow, "WILLOW")):
            res = client.put(f"/v1/libraries/{a_id}/teach/people/{pid}/primary-location", json={"path": str(prism / folder)})
            assert res.status_code == 200, res.text
        assert client.put(f"/v1/libraries/{a_id}/teach/people/{kestrel}/primary-location",
                          json={"path": str(tmp_path / "nope")}).status_code == 422

        plan = client.get(f"/v1/libraries/{a_id}/teach/people/{kestrel}/move-plan").json()
        assert (plan["moves"], plan["groups_waiting"]) == (3, 1)
        job = client.post(f"/v1/libraries/{a_id}/teach/people/{kestrel}/move", json={"expected_plan_hash": plan["plan_hash"]}).json()
        for _ in range(100):
            snap = client.get(f"/v1/libraries/{a_id}/scans/{job['id']}").json()
            if snap["state"] in ("succeeded", "failed"):
                break
            time.sleep(0.05)
        assert snap["state"] == "succeeded", snap
        assert sorted(p.name for p in (prism / "KESTREL").iterdir()) == ["0.jpg", "1.jpg", "2.jpg"]
        conn = open_library_db(prism)  # the index follows the files, faces and names included
        assert conn.execute("SELECT COUNT(*) FROM files f JOIN faces x ON x.file_id = f.id WHERE f.path LIKE 'KESTREL/%'").fetchone()[0] == 3
        conn.close()

        groups = client.get(f"/v1/libraries/{a_id}/teach/groups").json()
        assert [(g["people"], g["new_folder_parent"]) for g in groups] == [(["Kestrel", "Willow"], str(prism))]
        res = client.post(f"/v1/libraries/{a_id}/teach/groups/place",
                          json={"file_id": group, "choice": "new", "folder_name": "OT2", "remember": True}).json()
        assert res["moved"] == 1 and (prism / "OT2" / "group.jpg").exists()
        assert client.get(f"/v1/libraries/{a_id}/teach/groups").json() == []

        # A watched folder, opted in: a new picture of Kestrel is filed into her folder.
        assert client.put(f"/v1/libraries/{d_id}/auto-file", json={"enabled": True}).json() == {"enabled": True}
        from mediamind.core import placement
        from mediamind.store import global_people as gp_store
        conn = open_library_db(downloads)
        new = _file(conn, downloads, "new.jpg")
        teach.add_examples(conn, [_face(conn, new)], name="kestrel ")
        gp = gp_store.open_global_db()
        moves = placement.auto_file_moves(gp, conn, d_id, downloads, [str(downloads / "new.jpg")])
        assert [(m.file.file_id, m.dest) for m in moves] == [(new, str((prism / "KESTREL").resolve()))]
        placement.execute_moves(gp, client.app.state.registry, moves, label="auto-file")
        gp.close()
        assert (prism / "KESTREL" / "new.jpg").exists() and not (downloads / "new.jpg").exists()
        assert conn.execute("SELECT COUNT(*) FROM files WHERE id = ?", (new,)).fetchone()[0] == 0  # left its library
        conn.close()


def _wait(client, lib, job_id):
    for _ in range(200):
        snap = client.get(f"/v1/libraries/{lib}/scans/{job_id}").json()
        if snap["state"] in ("succeeded", "failed", "cancelled"):
            return snap
        time.sleep(0.05)
    raise AssertionError(snap)


def test_move_skips_copies_answered_groups_and_ignored_faces(tmp_path, monkeypatch):
    """The maintainer, 2026-09-27: a file already copied into Kestrel's folder isn't copied again; a group
    picture answered once isn't asked again for Willow; Willow ignored in a video doesn't make it
    a group picture."""
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    prism = tmp_path / "PRISM"
    (prism / "KESTREL").mkdir(parents=True)
    (prism / "WILLOW").mkdir()
    with TestClient(create_app()) as client:
        a_id = client.post("/v1/libraries", json={"path": str(prism)}).json()["id"]
        conn = open_library_db(prism)
        copied = _file(conn, prism, "copied.jpg")
        (prism / "KESTREL" / "copied (old).jpg").write_bytes(b"copied.jpg")          # the same bytes, already there
        conn.execute("UPDATE main.files SET size = ?, content_hash = ? WHERE id = ?",
                     (len(b"copied.jpg"), hash_file(prism / "copied.jpg"), copied))
        solo = _file(conn, prism, "solo.jpg")
        video = _file(conn, prism, "video.mp4", kind="video")
        group = _file(conn, prism, "group.jpg")
        kestrel = teach.add_examples(conn, [_face(conn, f) for f in (copied, solo, video, group)], name="Kestrel")
        willow_face = _face(conn, video, 200)
        willow = teach.add_examples(conn, [_face(conn, group, 200)], name="Willow")
        conn.execute("UPDATE main.faces SET person_id = ? WHERE id = ?", (willow, willow_face))
        rejected_matches.record(conn, "hvideo.mp4", P, (200, 0, 300, 100), willow)  # "Ignore" in review
        conn.commit()
        conn.close()
        for pid, folder in ((kestrel, "KESTREL"), (willow, "WILLOW")):
            client.put(f"/v1/libraries/{a_id}/teach/people/{pid}/primary-location", json={"path": str(prism / folder)})

        job = client.post(f"/v1/libraries/{a_id}/teach/people/{kestrel}/move-plan").json()
        plan = _wait(client, a_id, job["id"])
        assert plan["state"] == "succeeded" and plan["phase"] == "comparing", plan
        p = plan["result"]
        assert (p["moves"], p["already_there"], p["groups_waiting"]) == (2, 1, 1)   # solo + video; group waits
        assert p == client.get(f"/v1/libraries/{a_id}/teach/people/{kestrel}/move-plan").json()

        # Folders already there (an OT4 made earlier) are offered, not only a new one.
        (prism / "OT4").mkdir()
        (prism / ".mediamind").mkdir(exist_ok=True)
        q = client.get(f"/v1/libraries/{a_id}/teach/groups").json()[0]
        assert q["existing_folders"] is None  # listed on demand: a minute on a NAS
        from mediamind.core import placement
        placement.forget_group_folders()
        folders = client.get(f"/v1/libraries/{a_id}/teach/groups/{q['file_id']}/folders").json()
        names = [Path(f).name for f in folders["folders"]]
        assert "OT4" in names and "KESTREL" in names and ".mediamind" not in names, names
        assert client.post(f"/v1/libraries/{a_id}/teach/groups/place", json={
            "file_id": group, "choice": "existing", "folder_path": str(prism / "nope"), "remember": False}).status_code == 422
        res = client.post(f"/v1/libraries/{a_id}/teach/groups/place", json={
            "file_id": group, "choice": "existing", "folder_path": str(prism / "OT4"), "remember": False})
        assert res.status_code == 200, res.text
        assert res.json()["moved"] == 1 and (prism / "OT4" / "group.jpg").exists()
        assert client.get(f"/v1/libraries/{a_id}/teach/people/{willow}/move-plan").json()["groups_waiting"] == 0
        assert client.get(f"/v1/libraries/{a_id}/teach/groups").json() == []

        # Not scanned here: the sort job refuses at once, like the blocking route.
        assert client.post(f"/v1/libraries/{a_id}/teach/apply-job").status_code == 409
        conn = open_library_db(prism)
        insert(conn, "INSERT INTO scans (id, type, state, finished_at) VALUES ('s', 'faces', 'succeeded', 1)")
        conn.commit()
        conn.close()
        sort = _wait(client, a_id, client.post(f"/v1/libraries/{a_id}/teach/apply-job").json()["id"])
        assert sort["state"] == "succeeded" and "people" in sort["result"], sort


def test_cancelled_move_puts_everything_back(tmp_path, monkeypatch):
    """The maintainer, 2026-09-27: cancel must undo what was done, safely. A move cancelled after two
    of four files puts both back, removes the folder it created, and leaves the index as it was."""
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    from mediamind.core import placement
    from mediamind.core.libraries import LibraryRegistry
    from mediamind.store import global_people as gp_store

    lib = tmp_path / "PRISM"
    lib.mkdir()
    registry = LibraryRegistry()
    lib_id = registry.add(lib).id
    conn = open_library_db(lib)
    ids = [_file(conn, lib, f"{i}.jpg") for i in range(4)]
    conn.commit()
    before = sorted(tuple(r) for r in conn.execute("SELECT id, path FROM files"))
    conn.close()

    dest = lib / "NEW" / "KESTREL"
    moves = [placement.Placement(placement.NamedFile(lib_id, lib, fid, f"{i}.jpg", {"kestrel": "Kestrel"}), str(dest))
             for i, fid in enumerate(ids)]
    progress = []
    gp = gp_store.open_global_db()
    result = placement.execute_moves(gp, registry, moves, label="test", on_progress=lambda d, t: progress.append(d),
                                     should_cancel=lambda: progress and progress[-1] >= 2)
    gp.close()

    assert result["cancelled"] and result["rolled_back"] == 2 and result["moved"] == 0, result
    assert sorted(p.name for p in lib.glob("*.jpg")) == ["0.jpg", "1.jpg", "2.jpg", "3.jpg"]
    assert all((lib / f"{i}.jpg").read_bytes() == f"{i}.jpg".encode() for i in range(4))
    assert not (lib / "NEW").exists()                                   # the folders it made are gone
    conn = open_library_db(lib)
    assert sorted(tuple(r) for r in conn.execute("SELECT id, path FROM files")) == before
    conn.close()


def test_suggestions_only_ask_about_what_the_watcher_picked_up(tmp_path, monkeypatch):
    """The maintainer, 2026-09-27: Suggestions is for what watched folders just picked up; a scan he
    ran himself is answered in Who's who, never mixed into Suggestions."""
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    lib = tmp_path / "ARRIVALS"
    lib.mkdir()
    with TestClient(create_app()) as client:
        lib_id = client.post("/v1/libraries", json={"path": str(lib)}).json()["id"]
        conn = open_library_db(lib)
        scanned, arrived = _file(conn, lib, "scanned.jpg"), _file(conn, lib, "new/arrived.jpg")
        kestrel = teach.add_examples(conn, [_face(conn, _file(conn, lib, "example.jpg"))], name="Kestrel")
        # Other pictures of her, not copies of the example (that would be the same frame).
        for fid, emb in ((scanned, [1, 1, 0, 0]), (arrived, [0, 1, 1, 0])):
            insert(conn, "INSERT INTO pending_matches (face_id, person_id, confidence) VALUES (?, ?, 0.7)",
                         (_face(conn, fid, 300, emb), kestrel))
        insert(conn, "INSERT INTO watch_arrivals (path, arrived_at) VALUES ('new/arrived.jpg', ?)", (time.time(),))
        insert(conn, "INSERT INTO watch_arrivals (path, arrived_at) VALUES ('scanned.jpg', 0)")  # long ago
        conn.commit()
        conn.close()

        everything = client.get(f"/v1/libraries/{lib_id}/pending").json()
        just_arrived = client.get(f"/v1/libraries/{lib_id}/pending?arrived=true").json()
        assert sorted(p["path"] for p in everything) == ["new/arrived.jpg", "scanned.jpg"]
        assert [p["path"] for p in just_arrived] == ["new/arrived.jpg"]


def test_no_faces_keep_or_add_to_the_person_whose_folder_it_is_in(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    lib = tmp_path / "ORBIT"
    lib.mkdir()
    with TestClient(create_app()) as client:
        lib_id = client.post("/v1/libraries", json={"path": str(lib)}).json()["id"]
        conn = open_library_db(lib)
        tansy = teach.add_examples(conn, [_face(conn, _file(conn, lib, "TANSY/face.jpg"))], name="Tansy")
        _file(conn, lib, "TANSY/back.mp4", kind="video")
        _file(conn, lib, "TANSY/edits/sky.jpg")
        _file(conn, lib, "landscape.jpg")
        conn.commit()
        conn.close()
        client.put(f"/v1/libraries/{lib_id}/teach/people/{tansy}/primary-location", json={"path": str(lib / "TANSY")})

        listed = {f["path"]: f["folder_person"] for f in client.get(f"/v1/libraries/{lib_id}/teach/no-faces").json()}
        assert listed == {"landscape.jpg": None, "TANSY/back.mp4": "Tansy", "TANSY/edits/sky.jpg": "Tansy"}

        assert client.post(f"/v1/libraries/{lib_id}/teach/no-faces/answer", json={"paths": ["landscape.jpg"]}).status_code == 200
        assert client.post(f"/v1/libraries/{lib_id}/teach/no-faces/answer",
                           json={"paths": ["TANSY/back.mp4"], "person": "tansy"}).status_code == 200
        assert client.post(f"/v1/libraries/{lib_id}/teach/no-faces/answer",
                           json={"paths": ["TANSY/sky.jpg"], "person": "Tansy"}).status_code == 404
        assert client.post(f"/v1/libraries/{lib_id}/teach/no-faces/answer",
                           json={"paths": ["TANSY/edits/sky.jpg"], "person": "Nettle"}).status_code == 404

        assert [f["path"] for f in client.get(f"/v1/libraries/{lib_id}/teach/no-faces").json()] == ["TANSY/edits/sky.jpg"]
        assert client.get(f"/v1/libraries/{lib_id}/teach/stats").json().items() >= {"total": 4, "sorted": 2, "unsorted": 0, "no_faces": 2}.items()
        media = client.get(f"/v1/libraries/{lib_id}/persons/{tansy}/media").json()
        assert sorted(m["path"] for m in media) == ["TANSY/back.mp4", "TANSY/face.jpg"]

        # Gone from disk: the answer goes with it, so her pictures never list a missing file.
        (lib / "TANSY" / "back.mp4").unlink()
        client.post(f"/v1/libraries/{lib_id}/files/forget-missing")
        assert [m["path"] for m in client.get(f"/v1/libraries/{lib_id}/persons/{tansy}/media").json()] == ["TANSY/face.jpg"]


def test_no_faces_lists_still_answer_when_the_vault_cannot_resolve_paths(tmp_path, monkeypatch):
    """A locked vault: resolve() raises WinError 1326 instead of returning the path."""
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    lib = tmp_path / "ORBIT"
    lib.mkdir()
    with TestClient(create_app()) as client:
        lib_id = client.post("/v1/libraries", json={"path": str(lib)}).json()["id"]
        conn = open_library_db(lib)
        tansy = teach.add_examples(conn, [_face(conn, _file(conn, lib, "TANSY/face.jpg"))], name="Tansy")
        _file(conn, lib, "TANSY/back.mp4", kind="video")
        conn.commit()
        conn.close()
        client.put(f"/v1/libraries/{lib_id}/teach/people/{tansy}/primary-location", json={"path": str(lib / "TANSY")})

        real_resolve = Path.resolve

        def resolve(self, strict=False):
            if str(self).startswith(str(lib)):
                raise OSError(22, "The user name or password is incorrect", None, 1326)
            return real_resolve(self, strict)

        monkeypatch.setattr(Path, "resolve", resolve)
        res = client.get(f"/v1/libraries/{lib_id}/teach/no-faces")
        assert res.status_code == 200, res.text
        assert [(f["path"], f["folder_person"]) for f in res.json()] == [("TANSY/back.mp4", "Tansy")]
        assert client.get(f"/v1/libraries/{lib_id}/teach/no-faces/folders").status_code == 200


def test_a_moved_file_with_no_face_is_answered_by_where_it_landed(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    lib = tmp_path / "ORBIT"
    lib.mkdir()
    with TestClient(create_app()) as client:
        lib_id = client.post("/v1/libraries", json={"path": str(lib)}).json()["id"]
        conn = open_library_db(lib)
        tansy = teach.add_examples(conn, [_face(conn, _file(conn, lib, "TANSY/face.jpg"))], name="Tansy")
        conn.commit()
        conn.close()
        client.put(f"/v1/libraries/{lib_id}/teach/people/{tansy}/primary-location", json={"path": str(lib / "TANSY")})

        assert client.get(f"/v1/libraries/{lib_id}/teach/no-faces/folders").json() == [
            {"name": "Tansy", "path": str((lib / "TANSY").resolve())}]

        # Moved before the watcher has indexed them at their new place.
        (lib / "Trips").mkdir()
        res = client.post(f"/v1/libraries/{lib_id}/teach/no-faces/moved", json={"destinations": [
            str(lib / "TANSY" / "stage.mp4"), str(lib / "Trips" / "sea.jpg"), str(tmp_path / "Elsewhere" / "x.jpg")]})
        assert res.status_code == 200, res.text

        conn = open_library_db(lib)
        _file(conn, lib, "TANSY/stage.mp4", kind="video")
        _file(conn, lib, "Trips/sea.jpg")
        conn.commit()
        conn.close()
        assert client.get(f"/v1/libraries/{lib_id}/teach/no-faces").json() == []
        media = client.get(f"/v1/libraries/{lib_id}/persons/{tansy}/media").json()
        assert sorted(m["path"] for m in media) == ["TANSY/face.jpg", "TANSY/stage.mp4"]
