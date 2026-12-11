"""The engine routes behind the switch and the "to settle" list."""

from __future__ import annotations

from types import SimpleNamespace

from fastapi.testclient import TestClient

from mediamind.api.routes import index as index_route
from mediamind.api.app import create_app
from mediamind.api.security import TOKEN_HEADER
from mediamind.store import switch
from mediamind.store.db import moved_marker
from test_migrate_index import _data, _done, _face, _folder, _person, _seed_folder_indexes  # noqa: F401


def test_preview_switch_and_settle(tmp_path, monkeypatch):
    monkeypatch.setattr(switch, "sqlite_is_safe", lambda version=None: True)
    restarts = []
    monkeypatch.setattr(index_route, "_restart_soon", lambda: restarts.append(1))
    _, a = _folder(tmp_path / "all")
    _, b = _folder(tmp_path / "all" / "inner")
    _face(a, "inner/x.jpg", _person(a, "Asha"))
    _face(b, "x.jpg", _person(b, "Bela", face=1))
    _done(a, b)
    (tmp_path / "all" / "inner" / "x.jpg").write_bytes(b"x")
    app = create_app(token="t")
    client = TestClient(app, headers={TOKEN_HEADER: "t"})
    app.state.job_manager = SimpleNamespace(active_jobs=lambda: [])  # made by the lifespan, not run here

    assert client.get("/v1/index").json()["switched"] is False
    assert client.get("/v1/index/settle").status_code == 404
    preview = client.post("/v1/index/preview").json()["report"]
    assert preview["to settle: two_names"] == 1 and not moved_marker().exists()
    assert client.post("/v1/index/switch").status_code == 200 and restarts == [1]
    assert client.get("/v1/index").json() | {"sqlite": 0} == {
        "switched": True, "sqlite": 0, "sqlite_ok": True, "to_settle": 1}
    [item] = client.get("/v1/index/settle").json()["items"]
    assert item["picture"]["path"].endswith("x.jpg") and item["picture"]["video"] is False
    assert all("faces" in p for p in item["persons"])
    assert client.post(f"/v1/index/settle/{item['id']}", json={"answer": "nonsense"}).status_code == 409
    assert client.post(f"/v1/index/settle/{item['id']}", json={"answer": "none"}).status_code == 200
    assert client.get("/v1/index/settle").json()["items"] == []
