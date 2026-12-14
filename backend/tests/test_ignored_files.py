"""Ignore this file: its faces count for nothing, it waits on its own list, and it comes back."""

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image

from mediamind.api.app import create_app
from mediamind.core.faces import teach
from mediamind.core.ingest import ingest_path
from mediamind.store.db import open_library_db
from mediamind.store.embeddings import CachedFace, put_cached_faces

P = "fake"


def _picture(conn, root, rel, colour, faces=1):
    """A real picture, indexed the way the watcher does, with `faces` faces already found in it."""
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), colour).save(path)
    ingest_path(conn, root, path, provider=None, provider_id=P, warm_thumbnail=False)
    h = conn.execute("SELECT content_hash FROM files WHERE path = ?", (rel,)).fetchone()["content_hash"]
    emb = np.ones(4, np.float32) / 2
    put_cached_faces(conn, h, P, [CachedFace(0, (i * 100.0, 0.0, i * 100.0 + 90, 90.0), emb) for i in range(faces)])
    conn.commit()
    ingest_path(conn, root, path, provider=None, provider_id=P, warm_thumbnail=False)
    return h


def _faces(conn, rel):
    return conn.execute("SELECT f.id, f.person_id FROM faces f JOIN files fi ON fi.id = f.file_id WHERE fi.path = ?",
                        (rel,)).fetchall()


def test_an_ignored_file_loses_its_faces_until_it_is_brought_back(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    lib = tmp_path / "ORBIT"
    lib.mkdir()
    with TestClient(create_app()) as client:
        lib_id = client.post("/v1/libraries", json={"path": str(lib)}).json()["id"]
        conn = open_library_db(lib)
        _picture(conn, lib, "kept.jpg", "red")
        _picture(conn, lib, "poster.jpg", "blue", faces=2)
        _picture(conn, lib, "sky.jpg", "white", faces=0)
        tansy = teach.add_examples(conn, [_faces(conn, "kept.jpg")[0]["id"], _faces(conn, "poster.jpg")[0]["id"]],
                                   name="Tansy")
        conn.commit()
        assert len(_faces(conn, "poster.jpg")) == 2
        conn.close()
        stats = client.get(f"/v1/libraries/{lib_id}/teach/stats").json()
        assert (stats["sorted"], stats["no_faces"]) == (2, 1)

        res = client.post(f"/v1/libraries/{lib_id}/teach/ignored", json={"paths": ["poster.jpg"]})
        assert res.status_code == 200, res.text
        assert res.json() == {"ignored": ["poster.jpg"]}

        conn = open_library_db(lib)
        assert _faces(conn, "poster.jpg") == []
        # Indexed again (the watcher, a rescan): still nothing.
        ingest_path(conn, lib, lib / "poster.jpg", provider=None, provider_id=P, warm_thumbnail=False)
        assert _faces(conn, "poster.jpg") == []
        assert len(_faces(conn, "kept.jpg")) == 1
        conn.close()

        listed = client.get(f"/v1/libraries/{lib_id}/teach/ignored").json()
        assert [(f["path"], f["abs_path"]) for f in listed] == [("poster.jpg", str(lib / "poster.jpg"))]
        # Not a "no faces" question, and out of the counts.
        assert [f["path"] for f in client.get(f"/v1/libraries/{lib_id}/teach/no-faces").json()] == ["sky.jpg"]
        stats = client.get(f"/v1/libraries/{lib_id}/teach/stats").json()
        assert (stats["total"], stats["sorted"], stats["no_faces"]) == (2, 1, 1)
        assert client.get(f"/v1/libraries/{lib_id}/teach/ignored?under=elsewhere").json() == []

        res = client.post(f"/v1/libraries/{lib_id}/teach/ignored/restore", json={"paths": ["poster.jpg"]})
        assert res.status_code == 200, res.text
        assert res.json() == {"restored": ["poster.jpg"]}
        assert client.get(f"/v1/libraries/{lib_id}/teach/ignored").json() == []
        conn = open_library_db(lib)
        back = _faces(conn, "poster.jpg")
        assert len(back) == 2
        assert tansy in {f["person_id"] for f in back}  # the name it had
        conn.close()


def test_ignoring_a_file_not_in_the_index_says_so(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    lib = tmp_path / "ORBIT"
    lib.mkdir()
    with TestClient(create_app()) as client:
        lib_id = client.post("/v1/libraries", json={"path": str(lib)}).json()["id"]
        res = client.post(f"/v1/libraries/{lib_id}/teach/ignored", json={"paths": ["nope.jpg"]})
        assert res.status_code == 404
        assert "nope.jpg" in res.json()["detail"]


def test_an_ignored_file_leaves_its_duplicate_set(tmp_path, monkeypatch):
    from mediamind.core import to_do
    from mediamind.store.duplicates import load_scan
    from conftest import insert

    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    lib = tmp_path / "ORBIT"
    lib.mkdir()
    with TestClient(create_app()) as client:
        lib_id = client.post("/v1/libraries", json={"path": str(lib)}).json()["id"]
        conn = open_library_db(lib)
        a = _picture(conn, lib, "a.jpg", "red")
        b = _picture(conn, lib, "b.jpg", "green")
        c = _picture(conn, lib, "c.jpg", "blue")
        insert(conn, "INSERT INTO scans (id, type, state, started_at) VALUES ('s1', 'dedupe', 'succeeded', 1)")
        for gid, members in ((1, (("a.jpg", a), ("b.jpg", b))), (2, (("a.jpg", a), ("b.jpg", b), ("c.jpg", c)))):
            insert(conn, "INSERT INTO duplicate_groups (id, scan_id, match) VALUES (?, 's1', 'near')", (gid,))
            for path, h in members:
                insert(conn, "INSERT INTO duplicate_members (group_id, path, content_hash) VALUES (?, ?, ?)", (gid, path, h))
        conn.commit()
        assert to_do.duplicate_sets(conn) == 2
        conn.close()

        assert client.post(f"/v1/libraries/{lib_id}/teach/ignored", json={"paths": ["b.jpg"]}).status_code == 200

        conn = open_library_db(lib)
        assert to_do.duplicate_sets(conn) == 1
        scan = load_scan(conn)
        assert [[f.path for f in g.files] for g in scan.groups] == [["a.jpg", "c.jpg"]]
        conn.close()
