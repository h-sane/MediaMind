"""Inboxes: the folder's role, one guest rule, emptying an inbox into people's folders, and moves
that carry the user's answers into the folder the file lands in (core/reindex.py)."""

import time

import numpy as np
from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.core.faces import teach
from mediamind.core.hashing import hash_file
from mediamind.store.db import open_library_db
from mediamind.store.embeddings import CachedFace, put_cached_faces
from conftest import insert

P = "fake"


def _file(conn, root, rel, emb, x=0):
    """A real file, indexed as a scan would: true size, mtime and hash, its face found and cached."""
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(rel.encode() * 3)
    st = path.stat()
    h = hash_file(path)
    fid = insert(conn, "INSERT INTO files (path, kind, size, mtime, content_hash, decoded_ok, phash) VALUES (?, 'image', ?, ?, ?, 1, 'ff')",
                       (rel, st.st_size, st.st_mtime, h)).lastrowid
    bbox = (float(x), 0.0, float(x + 100), 100.0)
    e = np.asarray(emb, np.float32)
    put_cached_faces(conn, h, P, [CachedFace(0, bbox, e)])
    face = insert(conn, "INSERT INTO faces (file_id, provider_id, frame_no, bbox_x1, bbox_y1, bbox_x2, bbox_y2, embedding)"
                        " VALUES (?, ?, 0, ?, ?, ?, ?, ?)", (fid, P, *bbox, e.tobytes())).lastrowid
    conn.commit()
    return fid, face


def _wait(client, lib, job_id):
    for _ in range(400):
        snap = client.get(f"/v1/libraries/{lib}/scans/{job_id}").json()
        if snap["state"] in ("succeeded", "failed", "cancelled"):
            return snap
        time.sleep(0.05)
    raise AssertionError(snap)


def test_role_guess_choice_and_guest_rule(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    inbox = tmp_path / "Shared"
    inbox.mkdir()
    with TestClient(create_app()) as client:
        lid = client.post("/v1/libraries", json={"path": str(inbox)}).json()["id"]
        conn = open_library_db(inbox)
        a = [_file(conn, inbox, f"a{i}.jpg", [1, 0, 0, 0])[1] for i in range(4)]
        b = [_file(conn, inbox, "b.jpg", [0, 1, 0, 0])[1]]
        teach.add_examples(conn, a[:3], name="Ana")  # 3 examples: a member, in a people folder
        teach.add_examples(conn, b, name="Ben")
        conn.close()

        assert client.get(f"/v1/libraries/{lid}/role").json() == {"role": "people", "guessed": True,
                                                                  "reason": "People were named here as belonging to it."}
        v = np.asarray([0.7, 0.72, 0, 0], np.float32)
        conn = open_library_db(inbox)
        _, between = _file(conn, inbox, "between.jpg", v / np.linalg.norm(v))  # a little more like Ben
        conn.close()

        def best_guess() -> str:
            conn = open_library_db(inbox)
            try:
                teach.apply_in_registry(client.app.state.registry, lid, conn, P)
                r = conn.execute("""SELECT p.name FROM persons p WHERE p.id = COALESCE(
                                      (SELECT person_id FROM faces WHERE id = ?),
                                      (SELECT person_id FROM pending_matches WHERE face_id = ? AND decision IS NULL))""",
                                 (between, between)).fetchone()
                return r["name"] if r else None
            finally:
                conn.close()

        assert best_guess() == "Ana"  # a people folder: Ben, only a guest here, must beat Ana clearly

        assert client.put(f"/v1/libraries/{lid}/role", json={"role": "inbox"}).json()["role"] == "inbox"
        assert client.put(f"/v1/libraries/{lid}/role", json={"role": "nope"}).status_code == 422
        assert [l["role"] for l in client.get("/v1/libraries").json()] == ["inbox"]
        people = {p["name"]: p for p in client.get(f"/v1/libraries/{lid}/teach/people").json()}
        assert not people["Ben"]["guest"] and not people["Ana"]["guest"]  # nobody belongs to an inbox

        assert best_guess() == "Ben"  # an inbox: everyone sorted alike

        assert client.put(f"/v1/libraries/{lid}/role", json={"role": None}).json()["guessed"] is True


def test_empty_an_inbox_and_undo_keeps_every_answer(tmp_path, monkeypatch):
    """Larch's pictures move from the inbox to her folder in another (unwatched) library: her names
    travel with them and are indexed there at once, the gallery still has them, and Undo brings
    files and names back."""
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    inbox, bands = tmp_path / "Kotatogram Desktop", tmp_path / "BANDS"
    inbox.mkdir()
    (bands / "LARCH").mkdir(parents=True)
    with TestClient(create_app()) as client:
        in_id = client.post("/v1/libraries", json={"path": str(inbox)}).json()["id"]
        k_id = client.post("/v1/libraries", json={"path": str(bands)}).json()["id"]
        assert client.get(f"/v1/libraries/{in_id}/role").json()["role"] == "inbox"  # by its name

        conn = open_library_db(inbox)
        larch_faces = [_file(conn, inbox, f"chat/l{i}.jpg", [1, 0, 0, 0])[1] for i in range(3)]
        _, other = _file(conn, inbox, "x.jpg", [0, 0, 1, 0])
        larch = teach.add_examples(conn, larch_faces, name="Larch")
        teach.add_examples(conn, [other], name="Xu")  # no folder: stays
        conn.close()
        client.put(f"/v1/libraries/{in_id}/teach/people/{larch}/primary-location", json={"path": str(bands / "LARCH")})
        (bands / "LARCH" / "old.jpg").write_bytes(b"chat/l2.jpg" * 3)  # l2 is already there

        ready = client.get(f"/v1/libraries/{in_id}/inbox/ready").json()
        assert [(p["name"], p["files_here"], p["ready"], p["folder"] is not None) for p in ready["people"]] == [
            ("Larch", 3, 3, True), ("Xu", 1, 0, False)]

        plan = _wait(client, in_id, client.post(f"/v1/libraries/{in_id}/inbox/move-plan", json={"person": "Larch"}).json()["id"])["result"]
        assert (plan["moves"], plan["already_there"]) == (2, 1)
        assert plan["already_there_files"][0]["path"] == "chat/l2.jpg"
        bad = client.post(f"/v1/libraries/{in_id}/inbox/move", json={"person": "Larch", "expected_plan_hash": "x"}).json()
        assert _wait(client, in_id, bad["id"])["state"] == "failed"
        job = client.post(f"/v1/libraries/{in_id}/inbox/move", json={"person": "Larch", "expected_plan_hash": plan["plan_hash"]}).json()
        result = _wait(client, in_id, job["id"])["result"]
        assert result["moved"] == 2 and result["manifest_path"]

        assert sorted(p.name for p in (bands / "LARCH").iterdir()) == ["l0.jpg", "l1.jpg", "old.jpg"]
        conn = open_library_db(bands)  # indexed where they landed, still named Larch, still examples
        rows = conn.execute("SELECT f.path, p.name FROM files f JOIN faces x ON x.file_id = f.id"
                            " JOIN persons p ON p.id = x.person_id ORDER BY f.path").fetchall()
        assert [(r["path"], r["name"]) for r in rows] == [("LARCH/l0.jpg", "Larch"), ("LARCH/l1.jpg", "Larch")]
        assert len(teach.named_examples(conn, P)["larch"]) == 2
        conn.close()
        conn = open_library_db(inbox)
        assert [r["path"] for r in conn.execute("SELECT path FROM files ORDER BY path")] == ["chat/l2.jpg", "x.jpg"]
        conn.close()

        # The copy already in her folder: to the Recycle Bin only when asked, and only if still a copy.
        import mediamind.core.fsops as fsops
        trashed = []
        monkeypatch.setattr("send2trash.send2trash", lambda p: (trashed.append(p), __import__("os").remove(p)))
        res = client.post(f"/v1/libraries/{in_id}/inbox/remove-copies",
                          json={"person": "Larch", "paths": ["chat/l2.jpg", "x.jpg"]}).json()
        assert (res["removed"], res["kept"]) == (1, 1) and not (inbox / "chat" / "l2.jpg").exists()
        assert (inbox / "x.jpg").exists()

        # A later move (an auto-filed arrival, say) doesn't change what this move's Undo undoes.
        from mediamind.core import placement
        from mediamind.store import global_people as gp_store
        conn = open_library_db(inbox)
        _, late = _file(conn, inbox, "late.jpg", [1, 0, 0, 0])
        teach.add_examples(conn, [late], name="Larch")
        gp = gp_store.open_global_db()
        moves = placement.auto_file_moves(gp, conn, in_id, inbox, [str(inbox / "late.jpg")])
        assert placement.execute_moves(gp, client.app.state.registry, moves, label="auto-file")["moved"] == 1
        gp.close()
        conn.close()

        undo = client.post("/v1/global/moves/undo", params={"manifest": result["manifest_path"]}).json()
        assert undo["ok"] is True
        assert (bands / "LARCH" / "late.jpg").exists()  # the later move stays
        assert sorted(p.name for p in (inbox / "chat").iterdir()) == ["l0.jpg", "l1.jpg"]
        conn = open_library_db(inbox)  # back, with their names
        rows = conn.execute("SELECT f.path, p.name FROM files f JOIN faces x ON x.file_id = f.id"
                            " LEFT JOIN persons p ON p.id = x.person_id WHERE f.path LIKE 'chat/%' ORDER BY f.path").fetchall()
        assert [(r["path"], r["name"]) for r in rows] == [("chat/l0.jpg", "Larch"), ("chat/l1.jpg", "Larch")]
        conn.close()
        conn = open_library_db(bands)
        assert [r["path"] for r in conn.execute("SELECT path FROM files")] == ["LARCH/late.jpg"]
        conn.close()
