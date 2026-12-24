"""Duplicates across folders (the maintainer, 2026-12-20): a copy in another folder is a set on the
folder's own Duplicates page, found without moving anything, whether or not the other drive is
connected, and a file that is gone never shows as an empty picture."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.core import copies
from mediamind.store.db import open_library_db
from test_arrival_summary import _index, _picture, _register
from test_watch_flow import _wait


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    with TestClient(create_app()) as c:
        c.app.state.watcher.stop()
        yield c


def _check(client, lib_id) -> dict:
    job = client.post(f"/v1/libraries/{lib_id}/scans", json={"type": "dedupe"}).json()
    snap = _wait(client, lib_id, job["id"])
    assert snap["state"] == "succeeded", snap["error"]
    return snap["result"]


def _page(client, lib_id, **params) -> dict:
    res = client.get(f"/v1/libraries/{lib_id}/duplicates", params=params)
    assert res.status_code == 200, res.text
    return res.json()


@pytest.fixture
def two(client, tmp_path):
    """KESTREL holds old.png; INBOX holds the same picture and one of its own. Neither was watched
    while the files landed, so no arrival ever compared them."""
    far, inbox = tmp_path / "KESTREL", tmp_path / "INBOX"
    far_id, inbox_id = _register(client, far), _register(client, inbox)
    _index(far, _picture(far / "old.png", 1))
    shutil.copy(far / "old.png", inbox / "new.png")
    _picture(inbox / "own.png", 2)
    return far, inbox, far_id, inbox_id


def test_a_check_finds_the_copy_in_another_folder_and_both_pages_show_it(client, two):
    far, inbox, far_id, inbox_id = two
    assert _check(client, inbox_id)["elsewhere"] == 1
    (group,) = _page(client, inbox_id)["groups"]
    assert group["id"] < 0 and group["match"] == "exact"
    mine, other = group["files"]
    assert (mine["path"], mine["folder"], mine["side"]) == ("new.png", None, "new")
    assert (other["path"], other["folder"], other["side"]) == (str(far / "old.png"), "KESTREL", "there")
    assert other["suggested_keep"] and mine["width"] == other["width"] == 96
    assert _check(client, inbox_id)["elsewhere"] == 0  # kept once, however often it is checked

    assert _check(client, far_id)["elsewhere"] == 0  # the same pair, seen from the other side
    (group,) = _page(client, far_id)["groups"]
    assert [f["path"] for f in group["files"]] == ["old.png", str(inbox / "new.png")]


def test_a_copy_on_a_drive_that_is_away_still_shows_and_says_so(client, two, monkeypatch):
    far, inbox, _, inbox_id = two
    up = {"far": False}
    monkeypatch.setattr(copies, "reachable_now", lambda root: up["far"] or Path(root) != Path(str(far)))
    _check(client, inbox_id)
    page = _page(client, inbox_id)
    assert [f["state"] for f in page["groups"][0]["files"]] == ["ok", "offline"]
    assert _page(client, inbox_id, known=page["version"])["unchanged"]
    up["far"] = True  # connected: the next question says so, with no new check
    again = _page(client, inbox_id, known=page["version"])
    assert not again["unchanged"] and [f["state"] for f in again["groups"][0]["files"]] == ["ok", "ok"]


def test_a_file_the_index_already_dropped_is_not_matched_on_a_drive_that_is_away(client, two, monkeypatch):
    far, _, _, inbox_id = two
    conn = open_library_db(far)
    conn.execute("DELETE FROM main.files")
    conn.commit()
    conn.close()
    monkeypatch.setattr(copies, "reachable_now", lambda root: Path(root) != Path(str(far)))
    assert _check(client, inbox_id)["elsewhere"] == 0


def test_a_file_moved_or_deleted_since_the_check_leaves_the_page(client, tmp_path):
    inbox = tmp_path / "INBOX"
    inbox_id = _register(client, inbox)
    a = _picture(inbox / "a.png", 1)
    b = Path(shutil.copy(a, inbox / "b.png"))
    c = Path(shutil.copy(a, inbox / "c.png"))
    _check(client, inbox_id)
    page = _page(client, inbox_id)
    assert len(page["groups"][0]["files"]) == 3
    member = next(f["id"] for f in page["groups"][0]["files"] if f["path"] == "c.png")
    c.unlink()
    assert len(_page(client, inbox_id, known=page["version"])["groups"][0]["files"]) == 2
    res = client.get(f"/v1/libraries/{inbox_id}/duplicates/files/{member}/thumbnail")
    assert res.status_code == 404  # says it is gone, not "cannot decode"
    b.unlink()
    assert _page(client, inbox_id)["groups"] == []


def test_keep_both_ends_the_pair_for_good_and_removing_one_side_works(client, two):
    far, inbox, _, inbox_id = two
    _check(client, inbox_id)
    pair = -_page(client, inbox_id)["groups"][0]["id"]
    assert client.get(f"/v1/inbox/copies/{pair}/thumbnail", params={"side": "there"}).status_code == 200
    assert client.post(f"/v1/inbox/copies/{pair}/keep").status_code == 200
    assert _page(client, inbox_id)["groups"] == []
    assert _check(client, inbox_id)["elsewhere"] == 0


def test_two_files_of_the_same_folder_are_never_a_pair(client, tmp_path):
    """A folder registered inside another: both files are in the outer one, whose own check lists them."""
    outer, inner = tmp_path / "BANDS", tmp_path / "BANDS" / "KESTREL"
    inner_id, outer_id = _register(client, inner), _register(client, outer)
    _picture(inner / "a.png", 1)
    shutil.copy(inner / "a.png", outer / "b.png")
    _check(client, outer_id)
    assert [g["id"] > 0 for g in _page(client, outer_id)["groups"]] == [True]
    _check(client, inner_id)
    assert [g["id"] < 0 for g in _page(client, inner_id)["groups"]] == [True]
    assert [g["id"] > 0 for g in _page(client, outer_id)["groups"]] == [True]


def test_suggestions_are_about_watched_folders_only(client, two):
    _, inbox, far_id, inbox_id = two
    _check(client, inbox_id)
    _check(client, far_id)
    entries = lambda: {e["key"]: e for e in client.get("/v1/notices").json()["entries"]}
    assert entries() == {}
    assert client.put("/v1/libraries/watch", json={"path": str(inbox), "watched": True}).status_code == 200
    got = entries()
    assert set(got) == {f"duplicates:{inbox_id}"}
    assert got[f"duplicates:{inbox_id}"]["count"] == got[f"duplicates:{inbox_id}"]["elsewhere"] == 1
    (inbox / "new.png").unlink()
    from mediamind.api.routes import notices
    notices.forget(inbox_id)
    assert entries() == {}


def test_a_drive_unplugged_a_moment_ago_is_away_not_emptied(client, two):
    """The cached answer still says the drive is there; its files must not read as deleted."""
    far, inbox, _, inbox_id = two
    _check(client, inbox_id)
    assert _page(client, inbox_id)["groups"][0]["files"][1]["state"] == "ok"
    far.rename(far.with_name("away"))
    groups = _page(client, inbox_id)["groups"]
    assert [f["state"] for f in groups[0]["files"]] == ["ok", "offline"]


def test_a_busy_drive_is_not_away_and_its_missing_files_are_not_offline(tmp_path, monkeypatch):
    """2026-12-25: a deleted file on an open but busy vault was shown as "drive isn't connected"."""
    from types import SimpleNamespace

    _picture(tmp_path / "there.png", 1)
    page, job = (copies.Presence([SimpleNamespace(root=tmp_path)], patient=p) for p in (False, True))
    monkeypatch.setattr(copies, "run_with_timeout", lambda *a, **k: copies.TIMED_OUT)
    names = ("there.png", "a.png", "b.png")
    assert [page.state(str(tmp_path / n)) for n in names] == ["ok", "gone", "gone"]
    assert [job.state(str(tmp_path / n)) for n in names] == ["ok", "offline", "offline"]  # nothing forgotten on a guess
    monkeypatch.setattr(copies, "_listing", lambda *a: None)
    assert copies.Presence([SimpleNamespace(root=tmp_path)]).state(str(tmp_path / "there.png")) == "ok"


def test_a_set_follows_a_file_moved_by_the_app(client, tmp_path):
    """Moved deeper into the same folder the set stays whole; moved to another folder it is a pair."""
    inbox, far = tmp_path / "INBOX", tmp_path / "ARCHIVE"
    (inbox / "KESTREL").mkdir(parents=True)
    inbox_id, _ = _register(client, inbox), _register(client, far)
    a = _picture(inbox / "a.png", 1)
    shutil.copy(a, inbox / "b.png")
    _check(client, inbox_id)
    from mediamind.core import copies as core_copies
    from mediamind.core.reindex import reindex_moved
    from mediamind.store import fingerprints
    from mediamind.store import global_people as gp_store
    registry = client.app.state.registry

    def move(src, dest):
        shutil.move(src, dest)
        reindex_moved(registry, [(str(src), str(dest))])  # as placement.execute_moves does
        gp = gp_store.open_global_db()
        fingerprints.move_paths(gp, [(str(src), str(dest))], registry.list())
        gp.commit()
        gp.close()

    move(a, inbox / "KESTREL" / "a.png")
    files = _page(client, inbox_id)["groups"][0]["files"]
    assert sorted(f["path"] for f in files) == ["KESTREL/a.png", "b.png"]
    move(inbox / "KESTREL" / "a.png", far / "a.png")
    core_copies.record_folder(registry, inbox_id)
    groups = _page(client, inbox_id)["groups"]
    assert [g["id"] < 0 for g in groups] == [True]
    assert [Path(f["path"]).name for f in groups[0]["files"]] == ["b.png", "a.png"]


def test_a_slow_drive_holds_nothing_up_and_is_not_called_away(client, two, monkeypatch):
    """A vault can take half a minute to list a big folder: the page answers at once, says nothing
    untrue about it, and knows once the listing is in."""
    import time
    far, inbox, _, inbox_id = two
    _check(client, inbox_id)
    copies._listings.clear()
    real = copies.names_in
    slow = [1.5]

    def names_in(folder):
        if Path(folder) == far or copies.under(folder, str(far)):
            time.sleep(slow[0])
        return real(folder)

    monkeypatch.setattr(copies, "names_in", names_in)
    monkeypatch.setattr(copies, "PAGE_WAIT_SECONDS", 0.3)
    for f in far.rglob("*.png"):
        f.unlink()
    started = time.monotonic()
    groups = _page(client, inbox_id)["groups"]
    assert time.monotonic() - started < 1.2
    assert [f["state"] for f in groups[0]["files"]] == ["ok", "ok"]
    slow[0] = 0
    time.sleep(1.6)
    assert _page(client, inbox_id)["groups"] == []


def test_no_folder_is_listed_while_the_users_files_are_being_moved(client, two, monkeypatch):
    """A vault serves one caller at a time: a move of 30 files waited 12 minutes behind these listings."""
    from mediamind.store.db import open_library_db
    from mediamind.store.missing_files import forget_missing
    _, inbox, _, inbox_id = two
    _check(client, inbox_id)
    before = _page(client, inbox_id)["groups"]
    (inbox / "new.png").unlink()
    monkeypatch.setattr(copies, "stand_aside", lambda: True)
    monkeypatch.setattr(copies, "names_in", lambda folder: pytest.fail("listed a folder"))
    conn = open_library_db(inbox)
    assert forget_missing(conn, inbox) == 0
    conn.close()
    assert len(_page(client, inbox_id)["groups"]) == len(before)
