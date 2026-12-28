"""Folders inside a scanned folder that are ignored, or left out of its watch
(core/folder_choices.py, core/ignored_folders.py): driven through the app's own scans and routes."""

from __future__ import annotations

import os
import shutil
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest
from conftest import BLUE, RED, make_image

from mediamind.core import folder_choices, ignored_folders
from mediamind.core.ingest_worker import IngestWorker
from mediamind.core.jobs import JobManager
from mediamind.core.libraries import LibraryRegistry
from mediamind.core.scanner import scan_folder
from mediamind.core.watcher import LibraryWatcher
from mediamind.core.watcher_settle import catch_up_delta
from mediamind.providers.fake import FakeColorProvider
from mediamind.store import ghost_names
from mediamind.store.db import open_library_db
from test_duplicates_in_people_scan import _scan, client  # noqa: F401  (a fixture)

GREEN = (0, 255, 0)


@pytest.fixture
def album(client, tmp_path):  # noqa: F811
    """Yarrow (red) in her own folder; Tansy (blue) in hers, with one more picture lying outside;
    "Yarrow trips" only starts like Yarrow's folder. Scanned, and both named."""
    root = tmp_path / "ALBUM"
    make_image(root / "Yarrow" / "y1.jpg", RED)
    make_image(root / "Yarrow trips" / "y2.png", RED, (80, 80))
    make_image(root / "Tansy" / "t1.png", BLUE)
    make_image(root / "Tansy" / "deep" / "t2.png", BLUE, (80, 80))
    make_image(root / "Fern" / "f1.png", GREEN)
    shutil.copy(root / "Tansy" / "t1.png", root / "loose.png")
    lib_id = client.post("/v1/libraries", json={"path": str(root)}).json()["id"]
    snap = _scan(client, lib_id, {"type": "faces", "with_duplicates": True})
    assert snap["state"] == "succeeded", snap["error"]
    for name, rels in (("Yarrow", ("Yarrow/y1.jpg", "Yarrow trips/y2.png")),
                       ("Tansy", ("Tansy/t1.png", "Tansy/deep/t2.png", "loose.png"))):
        faces = [f for f, p in _rows(root, "SELECT f.id, fi.path FROM faces f JOIN files fi ON fi.id = f.file_id") if p in rels]
        res = client.post(f"/v1/libraries/{lib_id}/teach/examples", json={"face_ids": faces, "name": name})
        assert res.status_code == 200, res.text
    assert _named(root)["Tansy/deep/t2.png"] == "Tansy"
    return client, root, lib_id


def _rows(root: Path, sql: str, *params) -> list[tuple]:
    conn = open_library_db(root)
    try:
        return [tuple(r) for r in conn.execute(sql, params)]
    finally:
        conn.close()


def _named(root: Path) -> dict[str, str]:
    return dict(_rows(root, "SELECT fi.path, p.name FROM faces f JOIN files fi ON fi.id = f.file_id"
                            " JOIN persons p ON p.id = f.person_id WHERE p.name IS NOT NULL"))


def _change(client, root, **what) -> dict:  # noqa: F811
    res = client.put("/v1/folder-choices", json={"path": str(root), **what})
    assert res.status_code == 200, res.text
    return res.json()


def _files(root: Path) -> set[str]:
    return {r[0] for r in _rows(root, "SELECT path FROM files")}


def test_an_ignored_folder_is_gone_until_it_is_brought_back(album):
    client, root, lib_id = album  # noqa: F811
    assert len(client.get(f"/v1/libraries/{lib_id}/duplicates").json()["groups"]) == 1
    before = {p: p.stat().st_mtime_ns for p in root.rglob("*.*")}

    assert {k: v for k, v in _change(client, root, ignore=["Tansy"]).items() if k not in ("duplicates_only", "faces_removed", "waiting")} == {"removed": 2, "returned": 0, "ignored": 1, "restored": 0}
    outside = {"Yarrow/y1.jpg", "Yarrow trips/y2.png", "Fern/f1.png", "loose.png"}
    assert _files(root) == outside
    # The same picture outside the folder keeps its face and its name.
    assert _named(root)["loose.png"] == "Tansy"
    assert client.get(f"/v1/libraries/{lib_id}/duplicates").json()["groups"] == []

    # Another scan of the whole folder doesn't bring it back.
    snap = _scan(client, lib_id, {"type": "faces", "with_duplicates": True})
    assert snap["state"] == "succeeded", snap["error"]
    assert _files(root) == outside and _named(root)["loose.png"] == "Tansy"

    assert {k: v for k, v in _change(client, root, restore=["Tansy"]).items() if k not in ("duplicates_only", "faces_removed", "waiting")} == {"removed": 0, "returned": 2, "ignored": 0, "restored": 1}
    assert _files(root) == outside | {"Tansy/t1.png", "Tansy/deep/t2.png"}
    snap = _scan(client, lib_id, {"type": "faces", "with_duplicates": True})
    assert snap["state"] == "succeeded", snap["error"]
    named = _named(root)
    assert named["Tansy/t1.png"] == named["Tansy/deep/t2.png"] == "Tansy"
    assert len(client.get(f"/v1/libraries/{lib_id}/duplicates").json()["groups"]) == 1
    assert {p: p.stat().st_mtime_ns for p in root.rglob("*.*")} == before


def test_nothing_is_read_again_after_bringing_a_folder_back(album, monkeypatch):
    client, root, lib_id = album  # noqa: F811
    _change(client, root, ignore=["Tansy"])
    _change(client, root, restore=["Tansy"])
    monkeypatch.setattr(FakeColorProvider, "get_faces", lambda *_: pytest.fail("the face model ran again"))
    from mediamind.core import hashing

    monkeypatch.setattr(hashing, "hash_file", lambda *_a, **_k: pytest.fail("a file was read again"))
    assert _scan(client, lib_id, {"type": "faces"})["state"] == "succeeded"
    assert _named(root)["Tansy/deep/t2.png"] == "Tansy"


def test_a_name_whose_only_pictures_are_ignored_is_kept(album):
    client, root, lib_id = album  # noqa: F811
    _change(client, root, ignore=["Yarrow", "Yarrow trips"])
    assert _scan(client, lib_id, {"type": "faces"})["state"] == "succeeded"
    if os.environ.get("MEDIAMIND_INDEX") == "unified":
        conn = open_library_db(root)
        assert [g.name for g in ghost_names.find(conn, keep_answered=False)] == []
        conn.close()
    _change(client, root, restore=["Yarrow", "Yarrow trips"])
    assert _scan(client, lib_id, {"type": "faces"})["state"] == "succeeded"
    assert _named(root)["Yarrow/y1.jpg"] == "Yarrow"


def test_only_that_folder_is_ignored_not_one_that_starts_the_same(album):
    client, root, _ = album  # noqa: F811
    _change(client, root, ignore=["Yarrow"])
    assert "Yarrow trips/y2.png" in _files(root) and "Yarrow/y1.jpg" not in _files(root)
    # One further down, by its path.
    _change(client, root, ignore=["Tansy/deep"])
    assert "Tansy/t1.png" in _files(root) and "Tansy/deep/t2.png" not in _files(root)
    listed = {f["path"]: f for f in client.get("/v1/folder-choices", params={"path": str(root)}).json()["folders"]}
    assert set(listed) == {"Yarrow", "Yarrow trips", "Tansy", "Fern", "Tansy/deep"}
    assert {p for p, f in listed.items() if f["ignored"]} == {"Tansy/deep", "Yarrow"}
    assert (listed["Tansy"]["files"], listed["Yarrow"]["files"]) == (1, None)


def test_tags_given_by_hand_come_back(album):
    client, root, _ = album  # noqa: F811
    from mediamind.store.unprocessed import tag_file

    conn = open_library_db(root)
    person = conn.execute("SELECT id FROM persons WHERE name = 'Yarrow'").fetchone()[0]
    assert tag_file(conn, "Fern/f1.png", person)
    conn.close()
    _change(client, root, ignore=["Fern"])
    assert _rows(root, "SELECT path FROM manual_tags") == []
    _change(client, root, restore=["Fern"])
    assert _rows(root, "SELECT path, person_id FROM manual_tags") == [("Fern/f1.png", person)]


def test_a_registered_folder_inside_goes_too_and_is_no_longer_watched(album):
    client, root, _ = album  # noqa: F811
    inner = client.post("/v1/libraries", json={"path": str(root / "Tansy")}).json()["id"]
    assert _scan(client, inner, {"type": "faces"})["state"] == "succeeded"
    client.put("/v1/libraries/watch", json={"path": str(root / "Tansy"), "watched": True})
    _change(client, root, ignore=["Tansy"])
    assert _files(root / "Tansy") == set()
    status = client.get("/v1/libraries/watch", params={"path": str(root / "Tansy")}).json()
    assert status["watched"] is False and Path(status["ignored_by"]) == root / "Tansy"
    # Neither scanned nor watched without a word: both say it is ignored.
    assert "ignored" in client.post(f"/v1/libraries/{inner}/scans", json={"type": "faces"}).json()["detail"]
    res = client.put("/v1/libraries/watch", json={"path": str(root / "Tansy" / "deep"), "watched": True})
    assert res.status_code == 409 and "Tansy is ignored" in res.json()["detail"]
    _change(client, root / "Tansy", restore=[""])
    assert _files(root / "Tansy") == {"t1.png", "deep/t2.png"}


def _settled(jm) -> None:
    for job in [j for j in jm._jobs.values() if j.type == "folder-choices"]:
        assert jm._done_events[job.id].wait(20) and job.state == "succeeded", job.error


@pytest.mark.parametrize("work", ["faces", "people-move"])
def test_a_choice_made_during_a_job_counts_at_once_and_the_index_follows(album, work):
    """The maintainer, 2026-12-28: "Wait until it is done, then try again" is never an answer."""
    client, root, lib_id = album  # noqa: F811
    go = threading.Event()
    jm = client.app.state.job_manager
    faced = _faced(root)
    job = jm.start(lib_id, work, lambda ctx: go.wait(20) and {})
    try:
        while jm.get(job.id).state == "queued":
            time.sleep(0.01)
        asked = time.monotonic()
        res = _change(client, root, ignore=["Tansy"], duplicates_only=["Yarrow"])
        assert time.monotonic() - asked < 5, "the user waits for the job"
        assert (res["waiting"], res["ignored"], res["duplicates_only"]) == (True, 1, 1)
        assert folder_choices.ignored_at(root / "Tansy") and folder_choices.duplicates_only_at(root / "Yarrow")
        assert "Tansy/t1.png" in _files(root)  # the job may still write it
        # Changed again before its turn came: the last one counts.
        assert _change(client, root, restore=["Yarrow"], ignore=["Fern"])["waiting"]
        assert ignored_folders.pending()  # what a start after a close goes on from
    finally:
        go.set()
    _settled(jm)
    assert not {f for f in _files(root) if f.startswith(("Tansy/", "Fern/"))}
    assert "Yarrow/y1.jpg" in _faced(root) and "Yarrow/y1.jpg" in faced
    assert ignored_folders.pending() == []
    _change(client, root, restore=["Tansy"])
    assert "Tansy/t1.png" in _files(root)


def test_a_choice_not_settled_before_a_close_is_settled_at_the_next_start(album):
    client, root, _ = album  # noqa: F811
    from mediamind.api.routes.folder_choices import settle
    ignored_folders.choose_now(client.app.state.registry, ignore=[str(root / "Tansy")], duplicates_only=[], restore=[])
    assert "Tansy/t1.png" in _files(root)
    settle(client.app.state)
    _settled(client.app.state.job_manager)
    assert "Tansy/t1.png" not in _files(root) and settle(client.app.state) is None


@pytest.mark.parametrize("bad", [
    "../other", "Tansy/../../x", "/etc",
    pytest.param("C:/Windows", marks=pytest.mark.skipif(os.name != "nt", reason="an ordinary folder name off Windows")),
])
def test_a_folder_outside_is_refused(album, bad):
    client, root, _ = album  # noqa: F811
    assert client.put("/v1/folder-choices", json={"path": str(root), "ignore": [bad]}).status_code == 422
    assert folder_choices.under(root) == ([], [], [])


# --- duplicates only ---

def _faced(root: Path) -> set[str]:
    return {r[0] for r in _rows(root, "SELECT fi.path FROM files fi WHERE fi.id IN (SELECT file_id FROM faces)")}


def test_duplicates_only_takes_the_faces_and_keeps_the_copies(album):
    client, root, lib_id = album  # noqa: F811
    before, named = _files(root), _named(root)
    pid = _rows(root, "SELECT id FROM persons WHERE name = 'Tansy'")[0][0]
    from mediamind.store.unprocessed import tag_file
    with closing(open_library_db(root)) as conn:
        tag_file(conn, "Tansy/deep/t2.png", pid)

    res = _change(client, root, duplicates_only=["Tansy"])
    assert (res["duplicates_only"], res["faces_removed"], res["removed"], res["restored"]) == (1, 2, 0, 0)
    assert _files(root) == before
    assert _faced(root) == before - {"Tansy/t1.png", "Tansy/deep/t2.png"}
    assert _named(root)["loose.png"] == "Tansy"  # the same picture outside keeps its name
    assert not _rows(root, "SELECT 1 FROM manual_tags")
    row = {f["name"]: f for f in client.get("/v1/folder-choices", params={"path": str(root)}).json()["folders"]}["Tansy"]
    assert row["duplicates_only"] and not row["ignored"] and row["watched"] and row["files"] == 2

    # Who's who does not take them for pictures without a face.
    stats = client.get(f"/v1/libraries/{lib_id}/teach/stats").json()
    assert stats["total"] == len(before) - 2 and stats["no_faces"] == 0
    assert client.get(f"/v1/libraries/{lib_id}/teach/no-faces").json() == []

    # A full scan finds the copy and no face; new files the same.
    make_image(root / "Tansy" / "new.png", RED, (90, 90))
    snap = _scan(client, lib_id, {"type": "faces", "with_duplicates": True})
    assert snap["state"] == "succeeded", snap["error"]
    assert "Tansy/new.png" in _files(root) and not {f for f in _faced(root) if f.startswith("Tansy/")}
    copies = {r[0] for r in _rows(root, "SELECT path FROM duplicate_members")}
    assert {"Tansy/t1.png", "loose.png"} <= copies

    # Ignored after that, and straight back in full: names and the hand label return.
    _change(client, root, ignore=["Tansy"])
    assert not {f for f in _files(root) if f.startswith("Tansy/")}
    assert _change(client, root, restore=["Tansy"])["returned"] == 3
    assert folder_choices.under(root) == ([], [], [])
    assert _scan(client, lib_id, {"type": "faces", "with_duplicates": True})["state"] == "succeeded"
    assert named.items() <= _named(root).items()
    assert _rows(root, "SELECT path, person_id FROM manual_tags") == [("Tansy/deep/t2.png", pid)]


def test_from_ignored_to_duplicates_only(album):
    client, root, _ = album  # noqa: F811
    before = _files(root)
    _change(client, root, ignore=["Tansy"])
    res = _change(client, root, duplicates_only=["Tansy"])
    assert (res["returned"], res["restored"]) == (2, 1)  # it wants a scan for its copies
    assert _files(root) == before and not {f for f in _faced(root) if f.startswith("Tansy/")}
    assert folder_choices.under(root) == ([], [], [str(root / "Tansy")])


def test_a_watched_folder_reads_no_faces_where_only_duplicates_count(album):
    client, root, lib_id = album  # noqa: F811
    registry = client.app.state.registry
    client.put("/v1/libraries/watch", json={"path": str(root), "watched": True, "faces": True})
    _change(client, root, duplicates_only=["Fern"])
    new = root / "Fern" / "new.png"
    assert not registry.faces_watched(new) and registry.faces_watched(root / "Tansy" / "new.png")
    make_image(new, RED, (90, 90))
    assert catch_up_delta(root) == [str(new)]  # still read, for its copies
    asked = []
    worker = IngestWorker(registry, JobManager(), provider_factory=lambda: asked.append(1), provider_id="fake-color",
                          ingest_fn=lambda conn, r, path, **kw: asked.append((path.name, kw["provider"])))
    worker._process_batch(lib_id, [str(new)])
    assert asked == [("new.png", None)]


def test_faces_follow_a_file_out_of_a_duplicates_only_folder_and_not_into_one(album):
    client, root, _ = album  # noqa: F811
    from mediamind.core.reindex import reindex_moved

    registry = client.app.state.registry
    _change(client, root, duplicates_only=["Tansy"])
    shutil.move(root / "Tansy" / "deep" / "t2.png", root / "t2.png")
    shutil.move(root / "loose.png", root / "Tansy" / "loose.png")
    reindex_moved(registry, [(str(root / "Tansy" / "deep" / "t2.png"), str(root / "t2.png")),
                             (str(root / "loose.png"), str(root / "Tansy" / "loose.png"))])
    assert _named(root)["t2.png"] == "Tansy"
    assert "Tansy/loose.png" in _files(root) and "Tansy/loose.png" not in _faced(root)


def test_the_folder_itself_for_duplicates_only(album):
    client, root, lib_id = album  # noqa: F811
    before = _files(root)
    _change(client, root, duplicates_only=[""])
    assert _files(root) == before and _faced(root) == set()
    assert client.get("/v1/libraries/watch", params={"path": str(root / "Fern")}).json()["duplicates_only_by"] == str(root)
    assert _scan(client, lib_id, {"type": "faces", "with_duplicates": True})["state"] == "succeeded"
    assert _files(root) == before and _faced(root) == set()


# --- watching ---

def test_a_watch_for_copies_never_starts_a_face_scan(album):
    client, root, lib_id = album  # noqa: F811
    scan = {"type": "faces", "with_duplicates": True, "watching": True}
    for faces, runs in ((False, "dedupe"), (True, "faces")):
        client.put("/v1/libraries/watch", json={"path": str(root), "watched": True, "faces": faces})
        assert client.post(f"/v1/libraries/{lib_id}/scans", json=scan).json()["type"] == runs
        assert _scan(client, lib_id, scan)["state"] == "succeeded"
    # Scan for People, asked for by itself, still looks for faces.
    client.put("/v1/libraries/watch", json={"path": str(root), "watched": True, "faces": False})
    assert client.post(f"/v1/libraries/{lib_id}/scans", json={**scan, "watching": False}).json()["type"] == "faces"


def test_a_folder_left_out_of_the_watch_keeps_what_is_known(album):
    client, root, lib_id = album  # noqa: F811
    registry = client.app.state.registry
    client.put("/v1/libraries/watch", json={"path": str(root), "watched": True, "faces": True})
    _change(client, root, unwatch=["Fern"])
    assert "Fern/f1.png" in _files(root)
    assert registry.watched_above(root / "Fern") is None and registry.watched_above(root / "Tansy") is not None
    assert not registry.faces_watched(root / "Fern" / "new.png") and registry.faces_watched(root / "Tansy" / "new.png")

    make_image(root / "Fern" / "new.png", GREEN, (90, 90))
    make_image(root / "Tansy" / "new.png", BLUE, (90, 90))
    assert catch_up_delta(root) == [str(root / "Tansy" / "new.png")]

    # The check that starts with the watch reads no new file there; a scan the user asks for does.
    for watching in (True, False):
        snap = _scan(client, lib_id, {"type": "faces", "with_duplicates": True, "watching": watching})
        assert snap["state"] == "succeeded", snap["error"]
        assert {"Fern/f1.png", "Tansy/new.png"} <= _files(root)
        assert ("Fern/new.png" in _files(root)) is not watching
    (root / "Fern" / "new2.png").write_bytes((root / "Fern" / "new.png").read_bytes())

    # Watch pressed on that folder: watched again, with the folder above it.
    status = client.put("/v1/libraries/watch", json={"path": str(root / "Fern"), "watched": True}).json()
    assert status["watched"] and status["covered_by"]["name"] == "ALBUM"
    assert catch_up_delta(root) == [str(root / "Fern" / "new2.png")]


def test_the_watcher_and_its_queue_leave_the_folder_alone(tmp_path):
    root = tmp_path / "ALBUM"
    for name in ("Fern", "Moss", "Tansy"):
        make_image(root / name / "a.png", RED)
    registry = LibraryRegistry()
    lib = registry.add(root)
    registry.set_watched(lib.id, True)
    ignored_folders.unwatch(registry, [str(root / "Fern")])
    ignored_folders.ignore(registry, [str(root / "Moss")])

    from mediamind.core.watcher import _WatchdogHandler

    watcher = LibraryWatcher(registry, lambda *_: None)
    handler = _WatchdogHandler(watcher, lib)
    for name in ("Fern", "Moss", "Tansy"):
        handler._record(str(root / name / "a.png"), False)
    assert list(watcher._native_dirty[lib.id]) == [str(root / "Tansy" / "a.png")]
    assert set(watcher._snapshot(lib)) == {str(root / "Tansy" / "a.png")}

    # Already in line when the folder was set aside.
    read = []
    worker = IngestWorker(registry, JobManager(), provider_factory=None, provider_id=None,
                          ingest_fn=lambda conn, r, path, **_: read.append(path.parent.name))
    worker._process_batch(lib.id, [str(root / n / "a.png") for n in ("Fern", "Moss", "Tansy")])
    assert read == ["Tansy"]


def test_a_file_moved_into_an_ignored_folder_leaves_the_index(album):
    client, root, _ = album  # noqa: F811
    from mediamind.core.reindex import reindex_moved

    _change(client, root, ignore=["Fern"])
    shutil.move(root / "loose.png", root / "Fern" / "loose.png")
    reindex_moved(client.app.state.registry, [(str(root / "loose.png"), str(root / "Fern" / "loose.png"))])
    assert not {f for f in _files(root) if "loose" in f}


def test_an_older_app_sharing_the_folder_list_never_sees_the_choices(tmp_path):
    root = tmp_path / "ALBUM"
    make_image(root / "Fern" / "a.png", RED)
    registry = LibraryRegistry()
    registry.add(root)
    ignored_folders.ignore(registry, [str(root / "Fern")])
    assert "Fern" not in registry._path.read_text(encoding="utf-8")
    folder_choices._kept = None
    assert folder_choices.under(root) == ([str(root / "Fern")], [], [])
