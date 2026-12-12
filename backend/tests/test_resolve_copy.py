"""Comparing a waiting file with the identical one already filed (POST /copies/resolve)."""

import shutil

import pytest
from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.core.faces import teach
from mediamind.store.db import open_library_db
from test_inbox_flow import _file, _wait


@pytest.mark.parametrize("action,waiting_stays,old_stays,filed", [
    ("keep_existing", False, True, ["old name.jpg"]),
    ("keep_new", False, False, ["a.jpg"]),
    ("keep_both", False, True, ["a.jpg", "old name.jpg"]),
    ("delete_both", False, False, []),
])
def test_resolve_copy(tmp_path, monkeypatch, action, waiting_stays, old_stays, filed):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    inbox, home = tmp_path / "inbox", tmp_path / "Ana"
    inbox.mkdir()
    home.mkdir()
    with TestClient(create_app()) as client:
        lid = client.post("/v1/libraries", json={"path": str(inbox)}).json()["id"]
        conn = open_library_db(inbox)
        teach.add_examples(conn, [_file(conn, inbox, "a.jpg", [1, 0, 0, 0])[1]], name="Ana")
        pid = conn.execute("SELECT id FROM persons WHERE name = 'Ana'").fetchone()[0]
        conn.close()
        shutil.copy(inbox / "a.jpg", home / "old name.jpg")
        assert client.put(f"/v1/libraries/{lid}/teach/people/{pid}/primary-location", json={"path": str(home)}).status_code == 200

        job = client.post(f"/v1/libraries/{lid}/inbox/move", json={"person": "Ana"}).json()
        (pair,) = _wait(client, lid, job["id"])["result"]["already_there_files"]
        assert pair["path"] == "a.jpg" and pair["existing"].endswith("old name.jpg")

        res = client.post(f"/v1/libraries/{lid}/copies/resolve",
                          json={"path": pair["path"], "existing": pair["existing"], "action": action, "permanent": True})
        assert res.status_code == 200, res.text
        assert (inbox / "a.jpg").exists() is waiting_stays
        assert (home / "old name.jpg").exists() is old_stays
        assert sorted(p.name for p in home.iterdir()) == filed


def test_resolve_copy_refuses_a_file_outside_the_folders(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "a.jpg").write_bytes(b"same")
    other = tmp_path / "elsewhere.jpg"
    other.write_bytes(b"same")
    with TestClient(create_app()) as client:
        lid = client.post("/v1/libraries", json={"path": str(inbox)}).json()["id"]
        res = client.post(f"/v1/libraries/{lid}/copies/resolve",
                          json={"path": "a.jpg", "existing": str(other), "action": "delete_both", "permanent": True})
        assert res.status_code == 422 and other.exists() and (inbox / "a.jpg").exists()
