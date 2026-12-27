"""A file still downloading is no scan's business until it is whole, and says so meanwhile."""

from __future__ import annotations

import os
import shutil
import sys
import time
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from conftest import insert
from mediamind.api.app import create_app
from mediamind.core import dedupe, downloading, placement
from mediamind.core.libraries import LibraryRegistry
from mediamind.core.scanner import scan_folder
from mediamind.core.watcher_settle import SettleTracker
from mediamind.store import global_people as gp_store
from mediamind.store.db import open_library_db
from mediamind.store.unprocessed import list_unprocessed, note_unprocessed
from test_duplicates_in_people_scan import _scan, client  # noqa: F401  (a fixture)
from test_unfinished_files import WHOLE_MP4

HALF = WHOLE_MP4[: len(WHOLE_MP4) - 40]
MONTH = 30 * 24 * 3600


def _known(root) -> set[str]:
    with closing(open_library_db(root)) as conn:
        return {r["path"] for r in conn.execute("SELECT path FROM files")}


def _apart(root) -> tuple[set[str], set[str]]:
    with closing(open_library_db(root)) as conn:
        whole, arriving = downloading.set_apart(root, list(scan_folder(root)), conn)
    return {f.path.name for f in whole}, {f.path.name for f in arriving}


def test_half_a_recent_file_is_apart_and_an_old_one_is_not(tmp_path):
    (tmp_path / "coming.mp4").write_bytes(HALF)
    (tmp_path / "whole.mp4").write_bytes(WHOLE_MP4)
    (tmp_path / "stopped.mp4").write_bytes(HALF)
    long_ago = time.time() - MONTH
    os.utime(tmp_path / "stopped.mp4", (long_ago, long_ago))
    whole, arriving = _apart(tmp_path)
    assert arriving == {"coming.mp4"}
    assert whole == {"whole.mp4", "stopped.mp4"}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows says who has a file open")
def test_a_file_another_program_is_writing_is_apart(tmp_path):
    with open(tmp_path / "coming.mp4", "wb") as f:
        assert _apart(tmp_path)[1] == {"coming.mp4"}  # nothing in it yet
        f.write(WHOLE_MP4)
        f.flush()
        assert _apart(tmp_path)[1] == {"coming.mp4"}  # all there, still being written
    assert _apart(tmp_path)[1] == set()


def test_no_scan_takes_in_a_file_still_downloading(client, tmp_path):  # noqa: F811
    root = tmp_path / "ARRIVALS"
    root.mkdir()
    (root / "coming.mp4").write_bytes(HALF)
    lib_id = client.post("/v1/libraries", json={"path": str(root)}).json()["id"]
    for scan in ({"type": "dedupe"}, {"type": "faces", "with_duplicates": True}):
        snap = _scan(client, lib_id, scan)
        assert snap["state"] == "succeeded", snap["error"]
        assert _known(root) == set()
        with closing(open_library_db(root)) as conn:
            assert not list_unprocessed(conn)
    files = client.get(f"/v1/libraries/{lib_id}/teach/no-faces").json()
    assert "coming.mp4" not in str(files)


def test_what_an_earlier_scan_recorded_of_it_goes(tmp_path):
    root, other = tmp_path / "ARRIVALS", tmp_path / "ALBUM"
    root.mkdir()
    other.mkdir()
    (root / "coming.mp4").write_bytes(HALF)
    (root / "whole.mp4").write_bytes(WHOLE_MP4)
    registry = LibraryRegistry()
    registry.add(root)
    with closing(open_library_db(root)) as conn:
        for name in ("coming.mp4", "whole.mp4"):
            insert(conn, "INSERT INTO files (path, size, mtime, kind) VALUES (?, 1, 1, 'video')", (name,))
            note_unprocessed(conn, name, "video", 1, "incomplete")
        conn.commit()
    with closing(gp_store.open_global_db()) as gp:
        for name in ("coming.mp4", "whole.mp4"):
            gp.execute("INSERT INTO main.arrival_copies (kind, library_id, path, content_hash, size, other_path, other_folder, at)"
                       " VALUES ('lookalike', 'x', ?, 'h', 1, ?, 'ALBUM', 1)", (str(root / name), str(other / name)))
        gp.commit()
    assert downloading.forget(registry, [str(root / "coming.mp4"), str(root / "whole.mp4")]) == 1
    assert _known(root) == {"whole.mp4"}
    with closing(gp_store.open_global_db()) as gp:
        assert [os.path.basename(r["path"]) for r in gp.execute("SELECT path FROM arrival_copies")] == ["whole.mp4"]


def test_half_a_video_never_passes_for_another_version_of_the_whole_one(tmp_path):
    (tmp_path / "half.mp4").write_bytes(HALF)
    entries = [f for f in scan_folder(tmp_path)]
    with closing(open_library_db(tmp_path)) as conn:
        assert not dedupe.video_signatures(conn, tmp_path, [("half.mp4", entries[0].size, entries[0].mtime)])


def _tracker():
    now = [1000.0]
    return SettleTracker(settle_seconds=2.0, clock=lambda: now[0]), now


def _pass(tracker, now, seconds):
    out = []
    for _ in range(seconds):
        out += [p for paths in tracker.release().values() for p in paths]
        now[0] += 1
    return out


def test_the_watcher_lists_it_until_it_is_whole(tmp_path):
    path = tmp_path / "coming.mp4"
    path.write_bytes(HALF)
    tracker, now = _tracker()
    tracker.hold("lib", [str(path)])
    assert _pass(tracker, now, 8) == []
    assert tracker.arriving() == [("lib", str(path), len(HALF))]
    assert tracker.take_newly_arriving() == [str(path)] and tracker.take_newly_arriving() == []
    path.write_bytes(WHOLE_MP4)
    assert _pass(tracker, now, 8) == [str(path)]
    assert tracker.arriving() == []


def test_a_download_that_stopped_long_ago_is_not_listed_as_downloading(tmp_path):
    path = tmp_path / "stopped.mp4"
    path.write_bytes(HALF)
    os.utime(path, (time.time() - MONTH,) * 2)
    tracker, now = _tracker()
    tracker.hold("lib", [str(path)])
    _pass(tracker, now, 8)
    assert tracker.arriving() == []


def test_a_download_that_stopped_minutes_ago_leaves_the_list_and_comes_back_when_it_goes_on(tmp_path):
    """Videos nobody was writing any more were shown as downloading for hours (2026-12-25)."""
    path = tmp_path / "paused.mp4"
    path.write_bytes(HALF)
    tracker, now = _tracker()
    tracker.hold("lib", [str(path)])
    _pass(tracker, now, 8)
    assert len(tracker.arriving()) == 1
    os.utime(path, (time.time() - 300,) * 2)
    assert _pass(tracker, now, 8) == [] and tracker.arriving() == []
    path.write_bytes(HALF + b"x")
    _pass(tracker, now, 2)
    assert len(tracker.arriving()) == 1


def test_the_route_says_where_it_is(tmp_path):
    root = tmp_path / "ARRIVALS"
    root.mkdir()
    (root / "coming.mp4").write_bytes(HALF)
    app = create_app()
    with TestClient(app) as c:
        lib_id = c.post("/v1/libraries", json={"path": str(root)}).json()["id"]
        app.state.watcher.downloading = lambda: [(lib_id, str(root / "coming.mp4"), 7)]
        (got,) = c.get("/v1/downloading").json()
    assert (got["size"], got["library_ids"], got["watched"]) == (7, [lib_id], False)


def _pictures(folder, count: int = 1, fmt: str = "JPEG") -> list:
    from test_unfinished_files import _picture

    out = [folder / f"p{i:03d}.{'jpg' if fmt == 'JPEG' else fmt.lower()}" for i in range(count)]
    for p in out:
        p.write_bytes(_picture(fmt))
    return out


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP"])
def test_a_whole_fresh_picture_is_not_decoded_to_know_it_is_whole(tmp_path, monkeypatch, fmt):
    """2026-12-27: every fresh picture was decoded whole before a scan, which then read it again."""
    whole, half = _pictures(tmp_path, 2, fmt)
    half.write_bytes(half.read_bytes()[:-30])
    asked = []
    real = downloading.unfinished
    monkeypatch.setattr(downloading, "unfinished", lambda p: asked.append(p.name) or real(p))
    assert _apart(tmp_path)[1] == {half.name}
    assert asked == [half.name]


def test_many_fresh_files_do_not_take_a_thread_each(tmp_path, monkeypatch):
    _pictures(tmp_path, 100)
    helpers = []
    real = downloading.run_with_timeout
    monkeypatch.setattr(downloading, "run_with_timeout", lambda *a, **k: helpers.append(1) or real(*a, **k))
    assert len(_apart(tmp_path)[0]) == 100
    assert len(helpers) <= 5


def test_a_file_that_stands_still_holds_up_no_other(tmp_path, monkeypatch):
    names = [p.name for p in _pictures(tmp_path, 5)]
    (tmp_path / names[4]).write_bytes(b"\xff\xd8\xff")
    go_on = __import__("threading").Event()
    real = downloading.is_arriving
    monkeypatch.setattr(downloading, "is_arriving", lambda f, known=False: go_on.wait(20) if f.path.name == names[1] else real(f, known))
    monkeypatch.setattr(downloading, "_PROBE_SECONDS", 0.3)
    try:
        whole, arriving = _apart(tmp_path)
    finally:
        go_on.set()
    assert arriving == {names[4]} and whole == set(names[:4])


def test_the_check_says_how_far_it_is_and_stops_when_asked(tmp_path):
    _pictures(tmp_path, 70)
    said, asked = [], []
    with closing(open_library_db(tmp_path)) as conn:
        files = list(scan_folder(tmp_path))
        downloading.set_apart(tmp_path, files, conn, lambda *a: said.append(a))
        assert downloading.set_apart(tmp_path, files, conn, lambda *a: asked.append(a), lambda: True) == (files, [])
    assert said == [(32, 70), (64, 70), (70, 70)] and not asked
