"""A deleted file leaves the index of every folder that holds it with the delete itself, and finding it
there never reads the folder's whole list."""

from __future__ import annotations

import os
import stat
import threading

import pytest
from fastapi.testclient import TestClient

from conftest import insert
from mediamind.api.app import create_app
from mediamind.core import fsops
from mediamind.store.db import open_library_db
from mediamind.store.missing_files import forget_missing


def _file(conn, root, rel: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(rel.encode())
    insert(conn, "INSERT INTO files (path, kind, size, mtime) VALUES (?, ?, ?, ?)",
           (rel, "image", path.stat().st_size, path.stat().st_mtime))


def _paths(root) -> set[str]:
    conn = open_library_db(root)
    try:
        return {r["path"] for r in conn.execute("SELECT path FROM files")}
    finally:
        conn.close()


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    root = tmp_path / "ORBIT"
    root.mkdir()
    with TestClient(create_app()) as client:
        client.post("/v1/libraries", json={"path": str(root)})
        conn = open_library_db(root)
        for rel in ("TANSY/one.jpg", "TANSY/two.jpg", "three.jpg"):
            _file(conn, root, rel)
        conn.commit()
        conn.close()
        yield client, root


def test_a_delete_takes_the_file_out_of_the_index(folder):
    client, root = folder
    report = client.post("/v1/fs/delete", json={"paths": [str(root / "TANSY/one.jpg")], "permanent": True}).json()
    assert report["ok"] and not (root / "TANSY/one.jpg").exists()
    assert _paths(root) == {"TANSY/two.jpg", "three.jpg"}


def test_what_the_app_deleted_itself_leaves_and_what_is_there_stays(folder):
    client, root = folder
    (root / "three.jpg").unlink()
    both = [str(root / "three.jpg"), str(root / "TANSY/two.jpg")]
    assert client.post("/v1/fs/deleted", json={"paths": both}).json() == {"removed": 1}
    assert _paths(root) == {"TANSY/one.jpg", "TANSY/two.jpg"}


def test_one_file_is_found_without_reading_the_list(folder):
    _, root = folder
    (root / "TANSY/one.jpg").unlink()
    conn = open_library_db(root)
    asked: list[str] = []
    conn.set_trace_callback(asked.append)
    assert forget_missing(conn, root, [str(root / "TANSY" / "one.jpg")]) == 1
    conn.set_trace_callback(None)
    conn.close()
    assert not any(q.strip() == "SELECT id, path FROM files" for q in asked)


@pytest.mark.skipif(os.name != "nt", reason="Windows file sharing")
def test_a_file_let_go_of_a_moment_later_is_deleted(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    path = tmp_path / "playing.mp4"
    path.write_bytes(b"video")
    held = open(path, "rb")
    threading.Timer(0.3, held.close).start()
    assert fsops.delete_entries([path], permanent=True).ok and not path.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows file sharing")
def test_a_file_in_use_stays_and_says_so(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    monkeypatch.setattr(fsops, "_IN_USE_WAITS", (0.01,))
    path = tmp_path / "playing.mp4"
    path.write_bytes(b"video")
    with open(path, "rb"):
        report = fsops.delete_entries([path], permanent=True)
    assert not report.ok and report.handled == 0 and path.read_bytes() == b"video"


def test_a_read_only_file_is_deleted(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    path = tmp_path / "kept.jpg"
    path.write_bytes(b"picture")
    path.chmod(stat.S_IREAD)
    assert fsops.delete_entries([path], permanent=True).ok and not path.exists()
