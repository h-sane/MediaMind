from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mediamind.api.app import create_app


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    with TestClient(create_app()) as c:
        yield c


def test_health(client: TestClient):
    body = client.get("/v1/health").json()
    assert body["status"] == "ok"


def test_token_auth(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    with TestClient(create_app(token="s3cret")) as c:
        assert c.get("/v1/health").status_code == 401
        assert c.get("/v1/health", headers={"X-MediaMind-Token": "s3cret"}).status_code == 200
        with c.websocket_connect("/v1/progress", headers={"X-MediaMind-Token": "s3cret"}):
            pass  # the token as a header keeps it out of the engine's log
        with pytest.raises(Exception):
            with c.websocket_connect("/v1/progress", headers={"X-MediaMind-Token": "nope"}) as ws:
                ws.receive_text()


def test_library_lifecycle(client: TestClient, tmp_path: Path):
    folder = tmp_path / "photos"
    folder.mkdir()

    created = client.post("/v1/libraries", json={"path": str(folder)})
    assert created.status_code == 201
    lib = created.json()
    assert lib["name"] == "photos"
    assert not (folder / ".mediamind").exists()  # nothing is written into the folder

    listed = client.get("/v1/libraries").json()
    assert [l["id"] for l in listed] == [lib["id"]]

    # adding the same folder again is idempotent
    again = client.post("/v1/libraries", json={"path": str(folder)})
    assert again.json()["id"] == lib["id"]
    assert len(client.get("/v1/libraries").json()) == 1

    assert client.delete(f"/v1/libraries/{lib['id']}").status_code == 204
    assert client.get("/v1/libraries").json() == []
    assert folder.is_dir()  # unregistering never touches user files


def test_add_nonexistent_folder_rejected(client: TestClient, tmp_path: Path):
    res = client.post("/v1/libraries", json={"path": str(tmp_path / "nope")})
    assert res.status_code == 400


def test_remove_unknown_library_404(client: TestClient):
    assert client.delete("/v1/libraries/doesnotexist").status_code == 404


def test_a_drive_that_drops_mid_request_is_out_of_reach_not_a_crash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path))
    app = create_app()

    @app.get("/v1/test-drive/{code}")
    def boom(code: int):
        err = OSError("I/O device error")
        err.winerror = code
        raise err

    with TestClient(app, raise_server_exceptions=False) as c:
        assert c.get("/v1/test-drive/1117").status_code == 409
        assert c.get("/v1/test-drive/5").status_code == 500   # access denied is still a bug to see


def test_a_busy_index_is_a_wait_not_a_crash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import sqlite3

    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path))
    app = create_app()

    @app.get("/v1/test-index/{what}")
    def boom(what: str):
        raise sqlite3.OperationalError("database is locked" if what == "locked" else "no such table: faces")

    with TestClient(app, raise_server_exceptions=False) as c:
        busy = c.get("/v1/test-index/locked")
        assert busy.status_code == 409 and "Try again" in busy.json()["detail"]
        assert c.get("/v1/test-index/other").status_code == 500   # a real bug still shows as one
