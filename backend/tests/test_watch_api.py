"""Watched folders are explicit (docs/WATCHDOG_PLAN.md D1): GET/PUT /v1/libraries/watch."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mediamind.api.app import create_app


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    with TestClient(create_app()) as c:
        yield c


def _status(client, path: Path) -> dict:
    res = client.get("/v1/libraries/watch", params={"path": str(path)})
    assert res.status_code == 200
    return res.json()


def _watch(client, path: Path, on: bool = True) -> dict:
    res = client.put("/v1/libraries/watch", json={"path": str(path), "watched": on})
    assert res.status_code == 200, res.text
    return res.json()


def test_a_scanned_folder_is_not_watched_until_the_user_says_so(client, tmp_path: Path):
    folder = tmp_path / "Downloads"
    folder.mkdir()
    lib = client.post("/v1/libraries", json={"path": str(folder)}).json()
    assert lib["watched"] is False
    assert _status(client, folder)["watched"] is False

    on = _watch(client, folder)
    assert on["watched"] is True and on["library_id"] == lib["id"]
    assert [l["watched"] for l in client.get("/v1/libraries").json()] == [True]

    off = _watch(client, folder, False)
    assert off["watched"] is False
    assert len(client.get("/v1/libraries").json()) == 1  # still registered, knowledge kept


def test_watching_a_never_scanned_folder_registers_it(client, tmp_path: Path):
    folder = tmp_path / "Inbox"
    folder.mkdir()
    assert _status(client, folder)["library_id"] is None
    on = _watch(client, folder)
    assert on["library_id"] and on["watched"] is True


def test_status_names_watched_subfolders_and_a_watched_parent(client, tmp_path: Path):
    parent = tmp_path / "BANDS"
    for name in ("Kestrel", "Xylo", "Nimbus"):
        (parent / name).mkdir(parents=True)
    _watch(client, parent / "Xylo")
    _watch(client, parent / "Kestrel")
    client.post("/v1/libraries", json={"path": str(parent / "Nimbus")})  # scanned, not watched

    status = _status(client, parent)
    assert [f["name"] for f in status["watched_inside"]] == ["Kestrel", "Xylo"]
    assert status["covered_by"] is None

    _watch(client, parent)
    inner = _status(client, parent / "Nimbus")
    assert inner["watched"] is False
    assert inner["covered_by"]["name"] == "BANDS"


def test_watch_status_by_library_id(client, tmp_path: Path):
    folder = tmp_path / "Camera"
    folder.mkdir()
    lib = client.post("/v1/libraries", json={"path": str(folder)}).json()
    res = client.get("/v1/libraries/watch", params={"library_id": lib["id"]})
    assert res.status_code == 200 and res.json()["library_id"] == lib["id"]
    assert client.get("/v1/libraries/watch", params={"library_id": "nope"}).status_code == 404


def test_libraries_json_without_the_watched_field_loads_as_unwatched(tmp_path: Path):
    from mediamind.core.libraries import LibraryRegistry

    reg_path = tmp_path / "libraries.json"
    reg_path.write_text('{"libraries": [{"id": "a1", "path": "%s", "name": "Old"}]}'
                        % str(tmp_path).replace("\\", "\\\\"), encoding="utf-8")
    assert LibraryRegistry(registry_path=reg_path).get("a1").watched is False


def test_watching_an_inbox_looks_for_faces_too(client, tmp_path: Path):
    folder = tmp_path / "Inbox"
    folder.mkdir()
    lib = client.post("/v1/libraries", json={"path": str(folder)}).json()
    assert client.put(f"/v1/libraries/{lib['id']}/role", json={"role": "inbox"}).status_code == 200
    assert _watch(client, folder)["faces"] is True

    client.put("/v1/libraries/watch", json={"path": str(folder), "watched": True, "faces": False})
    assert _watch(client, folder)["faces"] is False  # already watched: his choice stays


def test_watching_as_a_source_or_a_destination_saves_the_role_and_looks_for_faces(client, tmp_path: Path):
    """The watch choice names the kind of folder (s165): a source (inbox) or a destination (people)."""
    source, dest, plain = tmp_path / "Phone", tmp_path / "Family", tmp_path / "Plain"
    for f in (source, dest, plain):
        f.mkdir()
    s = client.put("/v1/libraries/watch", json={"path": str(source), "watched": True, "role": "inbox"}).json()
    d = client.put("/v1/libraries/watch", json={"path": str(dest), "watched": True, "role": "people"}).json()
    p = _watch(client, plain)
    assert (s["role"], s["faces"]) == ("inbox", True)
    assert (d["role"], d["faces"]) == ("people", True)
    assert (p["role"], p["faces"]) == (None, False)  # no role said: copies only, as before

    # Saying the role again on a folder watched copies-only turns faces on; an explicit off stays off.
    assert client.put("/v1/libraries/watch", json={"path": str(plain), "watched": True, "role": "people"}).json()["faces"] is True
    off = client.put("/v1/libraries/watch", json={"path": str(plain), "watched": True, "role": "people", "faces": False}).json()
    assert off["faces"] is False and off["role"] == "people"


def test_watch_refuses_an_unknown_role(client, tmp_path: Path):
    (tmp_path / "X").mkdir()
    res = client.put("/v1/libraries/watch", json={"path": str(tmp_path / "X"), "watched": True, "role": "garage"})
    assert res.status_code == 422


def test_a_change_is_kept_while_other_threads_read_the_list(tmp_path: Path):
    from mediamind.core.libraries import LibraryRegistry

    registry = LibraryRegistry(tmp_path / "libraries.json")
    stop = threading.Event()

    def read():
        while not stop.is_set():
            registry.list()

    readers = [threading.Thread(target=read) for _ in range(4)]
    for t in readers:
        t.start()
    try:
        for i in range(30):
            (tmp_path / f"f{i}").mkdir()
            registry.set_watched(registry.add(tmp_path / f"f{i}").id, True)
    finally:
        stop.set()
        for t in readers:
            t.join()
    assert sum(lib.watched for lib in LibraryRegistry(tmp_path / "libraries.json").list()) == 30
