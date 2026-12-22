"""Files moved in Explorer, also while MediaMind is closed (the maintainer, 2026-12-23): the ones it
knows only change place, and only the new ones are read."""

from __future__ import annotations

import os
import shutil
import time

import pytest
from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.core import moved_outside
from mediamind.store import missing_files
from mediamind.store.db import open_library_db, reads_unified
from test_watch_flow import RED, _picture, _source_scanned_once, client  # noqa: F401


def _names(root) -> dict[str, set]:
    conn = open_library_db(root)
    out: dict[str, set] = {}
    for r in conn.execute("SELECT fi.path, p.name FROM files fi LEFT JOIN faces f ON f.file_id = fi.id"
                          " LEFT JOIN persons p ON p.id = f.person_id"):
        out.setdefault(r[0], set()).add(r[1])
    conn.close()
    return out


def test_known_files_change_place_and_only_new_ones_are_read(client, tmp_path):  # noqa: F811
    src, _ = _source_scanned_once(client, tmp_path)
    if not reads_unified():
        pytest.skip("one index only")
    home = tmp_path / "ELSEWHERE"
    home.mkdir()
    home_id = client.post("/v1/libraries", json={"path": str(home)}).json()["id"]
    assert client.put("/v1/libraries/watch", json={"path": str(home), "watched": True, "role": "inbox"}).json()["faces"]
    before = _names(src)
    conn = open_library_db(src)
    record = conn.execute("SELECT id FROM files WHERE path = 'k0.png'").fetchone()[0]
    conn.close()

    os.rename(src / "k0.png", home / "k0.png")          # moved
    os.rename(src / "w0.png", home / "another name.png")  # moved and renamed
    shutil.copy2(src / "k1.png", home / "k1.png")       # copied: the first one is still there
    _picture(home / "new.png", RED, 900)
    read = []
    worker = client.app.state.ingest_worker
    real = worker._resolve_ingest_fn()
    worker._ingest_fn = lambda conn, root, path, **k: read.append(path.name) or real(conn, root, path, **k)
    worker._process_batch(home_id, [str(p) for p in home.iterdir()])

    assert set(read) == {"k1.png", "new.png"}
    there = _names(home)
    assert there["k0.png"] == before["k0.png"] == {"Kestrel"} and there["another name.png"] == before["w0.png"] == {"Willow"}
    assert not {"k0.png", "w0.png"} & set(_names(src)) and "k1.png" in _names(src)
    conn = open_library_db(home)
    assert conn.execute("SELECT id FROM files WHERE path = 'k0.png'").fetchone()[0] == record
    conn.close()


def test_files_moved_while_the_app_was_closed(client, tmp_path):  # noqa: F811
    """Five known files and five new ones land in a watched folder with MediaMind closed."""
    if not reads_unified():
        pytest.skip("one index only")
    src, _ = _source_scanned_once(client, tmp_path)
    home = tmp_path / "ELSEWHERE"
    _picture(home / "already here.png", RED, 899)
    home_id = client.post("/v1/libraries", json={"path": str(home)}).json()["id"]
    client.app.state.ingest_worker._process_batch(home_id, [str(home / "already here.png")])
    client.put("/v1/libraries/watch", json={"path": str(home), "watched": True, "role": "inbox"})
    before = _names(src)
    pm = client.app.state.providers
    client.app.state.ingest_worker.stop()

    known = ["k0.png", "k1.png", "k2.png", "w0.png", "w1.png"]
    for name in known:
        os.rename(src / name, home / name)
    for i in range(5):
        _picture(home / f"new{i}.png", RED, 950 + i)

    read = []
    with TestClient(create_app(provider_manager=pm)) as again:
        worker = again.app.state.ingest_worker
        real = worker._resolve_ingest_fn()
        worker._ingest_fn = lambda conn, root, path, **k: read.append(path.name) or real(conn, root, path, **k)
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and not (len(_names(home)) == 11 and not worker.busy):
            time.sleep(0.5)
    assert set(read) == {f"new{i}.png" for i in range(5)}
    there = _names(home)
    assert len(there) == 11 and all(there[n] == before[n] for n in known)
    assert not set(known) & set(_names(src))


def test_a_drive_that_is_away_has_moved_nothing(client, tmp_path, monkeypatch):  # noqa: F811
    src, _ = _source_scanned_once(client, tmp_path)
    if not reads_unified():
        pytest.skip("one index only")
    home = tmp_path / "ELSEWHERE"
    home.mkdir()
    client.post("/v1/libraries", json={"path": str(home)})
    os.rename(src / "k0.png", home / "k0.png")
    monkeypatch.setattr(moved_outside, "is_root_reachable", lambda root: False)
    assert moved_outside.follow(client.app.state.registry, [str(home / "k0.png")]) == [str(home / "k0.png")]
    assert "k0.png" in _names(src)


def test_a_missing_record_waits_for_files_on_their_way_in(client, tmp_path, monkeypatch):  # noqa: F811
    src, _ = _source_scanned_once(client, tmp_path)
    os.rename(src / "k0.png", tmp_path / "k0.png")
    conn = open_library_db(src)
    for on_the_way in (None, [str(tmp_path / "k0.png")]):  # None: just started, not known yet
        monkeypatch.setattr(missing_files, "arriving", lambda: on_the_way)
        missing_files.forget_missing(conn, src)
        assert "k0.png" in _names(src)  # the record is kept, and no list shows it meanwhile
        assert [name for _, name in missing_files.waiting[str(src)]] == ["k0.png"]
    other = tmp_path / "other.png"
    other.write_bytes(b"another size")
    monkeypatch.setattr(missing_files, "arriving", lambda: [str(other)])
    assert missing_files.forget_missing(conn, src) == 1
    conn.close()
