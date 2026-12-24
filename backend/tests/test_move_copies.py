"""A move that meets an exact copy hands it to the Duplicates page, the one place copies are answered."""

from __future__ import annotations

import shutil
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.core.faces import teach
from mediamind.store.db import open_library_db
from test_inbox_flow import _file, _wait


@pytest.fixture(params=["outside", "inside", "scanned"])
def album(request, tmp_path):
    """Tansy's picture in an inbox, and the same file already in her folder: a folder never
    scanned, one inside the inbox, or one scanned on its own."""
    inbox = tmp_path / "inbox"
    home = inbox / "Tansy" if request.param == "inside" else tmp_path / "Tansy"
    inbox.mkdir()
    home.mkdir(parents=True)
    with TestClient(create_app()) as client:
        lid = client.post("/v1/libraries", json={"path": str(inbox)}).json()["id"]
        client.put(f"/v1/libraries/{lid}/role", json={"role": "inbox"})
        if request.param == "scanned":
            client.post("/v1/libraries", json={"path": str(home)})
        with closing(open_library_db(inbox)) as conn:
            teach.add_examples(conn, [_file(conn, inbox, "a.jpg", [1, 0, 0, 0])[1]], name="Tansy")
            pid = conn.execute("SELECT id FROM persons WHERE name = 'Tansy'").fetchone()[0]
        shutil.copy(inbox / "a.jpg", home / "old name.jpg")
        assert client.put(f"/v1/libraries/{lid}/teach/people/{pid}/primary-location", json={"path": str(home)}).status_code == 200
        yield client, inbox, home, lid


def _ready(client, lid):
    r = client.get(f"/v1/libraries/{lid}/inbox/ready").json()
    return r["ready_total"], r["copies_total"], r["people"][0]["copies"]


def _move(client, lid):
    return _wait(client, lid, client.post(f"/v1/libraries/{lid}/inbox/move", json={"person": "Tansy"}).json()["id"])["result"]


def _sets(client, lid):
    return client.get(f"/v1/libraries/{lid}/duplicates").json()["groups"]


def test_the_copy_waits_on_duplicates_and_is_not_ready_any_more(album):
    client, inbox, home, lid = album
    assert _ready(client, lid) == (1, 0, [])
    result = _move(client, lid)
    assert (result["moved"], result["to_duplicates"]) == (0, 1)
    assert (inbox / "a.jpg").exists() and (home / "old name.jpg").exists()
    (group,) = _sets(client, lid)
    assert group["match"] == "exact" and len(group["files"]) == 2
    assert _ready(client, lid) == (0, 1, ["a.jpg"])
    _move(client, lid)
    assert _ready(client, lid)[0] == 0
    assert len(_sets(client, lid)) == 1  # met again: not listed twice


def test_once_the_copy_is_gone_it_is_ready_again(album):
    client, inbox, home, lid = album
    _move(client, lid)
    (home / "old name.jpg").unlink()
    from mediamind.core import copies, whos_who_cache
    copies._listings.clear()
    whos_who_cache.forget()
    assert _ready(client, lid)[0] == 1


def test_a_pair_the_user_keeps_moves(album):
    client, inbox, home, lid = album
    _move(client, lid)
    (group,) = _sets(client, lid)
    paths = [f.get("abs_path") or f["path"] for f in group["files"]]
    from pathlib import Path
    from mediamind.core import copy_sets, whos_who_cache
    copy_sets.keep(inbox, [str(Path(p) if Path(p).is_absolute() else inbox / p) for p in paths])
    whos_who_cache.forget()
    assert _ready(client, lid)[0] == 1
    assert _move(client, lid)["moved"] == 1
    assert sorted(p.name for p in home.iterdir()) == ["a.jpg", "old name.jpg"]
