"""Who's who: a person whose files are ready to move but who has no folder gets one made."""

from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.core.faces import teach
from mediamind.store.db import open_library_db
from test_people_folders import _face, _file


def _setup(tmp_path, monkeypatch, client):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    lib = tmp_path / "LIB"
    lib.mkdir()
    lib_id = client.post("/v1/libraries", json={"path": str(lib)}).json()["id"]
    conn = open_library_db(lib)
    pid = teach.add_examples(conn, [_face(conn, _file(conn, lib, "0.jpg"))], name="Kestrel")
    conn.commit()
    conn.close()
    return lib, lib_id, pid


def test_create_makes_the_folder_and_sets_it(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    with TestClient(create_app()) as client:
        lib, lib_id, pid = _setup(tmp_path, monkeypatch, client)
        url = f"/v1/libraries/{lib_id}/teach/people/{pid}/primary-location"
        res = client.put(url, json={"path": str(lib / "KESTREL"), "create": True})
        assert res.status_code == 200, res.text
        assert (lib / "KESTREL").is_dir()
        assert res.json()["primary_location"] == str((lib / "KESTREL").resolve())
        plan = client.get(f"/v1/libraries/{lib_id}/teach/people/{pid}/move-plan").json()
        assert plan["moves"] == 1

        # A folder already there is used as it is, with what is in it.
        (lib / "KESTREL" / "keep.txt").write_text("x")
        assert client.put(url, json={"path": str(lib / "KESTREL"), "create": True}).status_code == 200
        assert (lib / "KESTREL" / "keep.txt").exists()


def test_create_refuses_bad_places_and_names(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    with TestClient(create_app()) as client:
        lib, lib_id, pid = _setup(tmp_path, monkeypatch, client)
        url = f"/v1/libraries/{lib_id}/teach/people/{pid}/primary-location"
        (lib / "taken.txt").write_text("x")
        for path in (lib / "missing" / "KESTREL", lib / "bad?name", lib / "taken.txt", lib / ".mediamind" / "KESTREL"):
            res = client.put(url, json={"path": str(path), "create": True})
            assert res.status_code == 422, (path, res.text)
            assert res.json()["detail"]
        assert client.put(url, json={"path": None, "create": True}).status_code == 422
        assert not (lib / "missing").exists() and not (lib / "bad?name").exists()
