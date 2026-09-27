"""People folders: counts, primary folder by name, moving, group pictures, auto-filing."""

import time

import numpy as np
from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.core.faces import teach
from mediamind.store.db import open_library_db

P = "fake"


def _file(conn, root, rel, kind="image"):
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_bytes(rel.encode())
    return conn.execute("INSERT INTO files (path, kind, size, mtime, content_hash, decoded_ok) VALUES (?, ?, 1, 0, ?, 1)",
                        (rel, kind, "h" + rel)).lastrowid


def _face(conn, fid, x=0):
    return conn.execute("INSERT INTO faces (file_id, provider_id, bbox_x1, bbox_y1, bbox_x2, bbox_y2, embedding)"
                        " VALUES (?, ?, ?, 0, ?, 100, ?)", (fid, P, x, x + 100, np.ones(4, np.float32).tobytes())).lastrowid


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

        assert client.get(f"/v1/libraries/{a_id}/teach/stats").json() == {"total": 6, "sorted": 4, "unsorted": 1, "no_faces": 1}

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
