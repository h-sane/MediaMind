"""No faces found: what was never scanned, scanning it again, and not losing a file to a busy index."""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from mediamind.core import ingest, placement
from mediamind.core.faces import engine, rescan
from mediamind.core.jobs import Job, JobContext
from mediamind.core.scanner import ScannedFile, kind_of
from mediamind.providers.fake import FakeColorProvider
from mediamind.store import db
from mediamind.store.db import open_library_db
from mediamind.store.embeddings import put_cached_faces
from mediamind.store.rejected_faces import reject_face
from mediamind.store.unprocessed import list_unprocessed

PROVIDER = "fake-color"


class NoFaces(FakeColorProvider):
    def get_faces(self, frame):
        return []


def scanned(path: Path) -> ScannedFile:
    st = path.stat()
    return ScannedFile(path=path, kind=kind_of(path), size=st.st_size, mtime=st.st_mtime)


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "LOCK_WAITS", (0, 0))
    folder = tmp_path / "pictures"
    folder.mkdir()
    Image.new("RGB", (64, 64), (255, 0, 0)).save(folder / "red.jpg")
    return folder


def ctx() -> JobContext:
    return JobContext(Job(id="j", library_id="l", type="faces", state="running"), threading.Event(), None, None)


def listed(root: Path) -> dict[str, dict]:
    conn = open_library_db(root)
    try:
        return {f["path"]: f for f in placement.no_face_files(conn)}
    finally:
        conn.close()


def take_in(root: Path, name: str, provider) -> None:
    conn = open_library_db(root)
    try:
        ingest.ingest_file(conn, root, scanned(root / name), provider=provider,
                           provider_id=PROVIDER if provider else None, warm_thumbnail=False)
    finally:
        conn.close()


def test_a_file_never_scanned_is_told_from_one_without_faces(root):
    Image.new("RGB", (64, 64), (0, 255, 0)).save(root / "green.jpg")
    take_in(root, "red.jpg", None)
    take_in(root, "green.jpg", NoFaces())
    files = listed(root)
    assert files["red.jpg"]["scanned"] is False and files["red.jpg"]["retry"] is True
    assert files["green.jpg"]["scanned"] is True


def test_scanning_again_finds_the_face_and_the_file_leaves_the_list(root):
    take_in(root, "red.jpg", NoFaces())  # "no face" from a scan that missed it
    out = rescan.make_rescan_runner(root, ["red.jpg"], FakeColorProvider, PROVIDER)(ctx())
    assert out["found"] == 1 and out["faces"] >= 1
    assert listed(root) == {}


def test_faces_already_found_are_kept_not_looked_for_again(root):
    """Found, then lost between the two saves: the faces come from what is kept, with no model run."""
    take_in(root, "red.jpg", FakeColorProvider())
    conn = open_library_db(root)
    conn.execute("DELETE FROM main.faces")
    conn.commit()
    conn.close()
    assert listed(root)["red.jpg"]["scanned"] is False

    def never():
        raise AssertionError("the model must not run")

    assert rescan.make_rescan_runner(root, ["red.jpg"], never, PROVIDER)(ctx())["found"] == 1
    assert listed(root) == {}


def test_faces_marked_not_a_face_are_said_so_and_come_back_when_scanned_by_hand(root):
    take_in(root, "red.jpg", FakeColorProvider())
    conn = open_library_db(root)
    for row in conn.execute("SELECT id FROM faces").fetchall():
        reject_face(conn, row["id"])
    conn.close()
    assert listed(root)["red.jpg"]["scanned"] is True and listed(root)["red.jpg"]["reason"] == placement.MARKED_REASON

    def never():
        raise AssertionError("the model must not run")

    left = rescan.make_rescan_runner(root, ["red.jpg"], never, PROVIDER)(ctx())
    assert left["found"] == 0 and left["ignored"] == 1 and left["restored"] == 0
    back = rescan.make_rescan_runner(root, ["red.jpg"], never, PROVIDER, restore_ignored=True)(ctx())
    assert back["found"] == 1 and back["restored"] == 1
    assert listed(root) == {}


class HardOnly(FakeColorProvider):
    """Misses the face on the usual pass, finds it on the closer look."""

    def get_faces(self, frame):
        return []

    def get_faces_hard(self, frame):
        return FakeColorProvider.get_faces(self, frame)


def test_scanning_by_hand_takes_the_closer_look(root):
    take_in(root, "red.jpg", HardOnly())  # the usual pass stored "no face"
    assert listed(root)["red.jpg"]["scanned"] is True
    usual = rescan.make_rescan_runner(root, ["red.jpg"], HardOnly, PROVIDER)(ctx())
    assert usual["found"] == 0
    hard = rescan.make_rescan_runner(root, ["red.jpg"], HardOnly, PROVIDER, thorough=True)(ctx())
    assert hard["found"] == 1 and listed(root) == {}


def test_a_busy_index_is_waited_for(root, monkeypatch):
    real, calls = ingest.put_cached_faces, []

    def busy_once(*args):
        calls.append(1)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(*args)

    monkeypatch.setattr(ingest, "put_cached_faces", busy_once)
    take_in(root, "red.jpg", FakeColorProvider())
    assert len(calls) == 2 and listed(root) == {}


def test_a_file_lost_to_a_busy_index_is_noted_and_swept_up(root, monkeypatch):
    def busy(*_):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patched:
        patched.setattr(ingest, "put_cached_faces", busy)
        take_in(root, "red.jpg", FakeColorProvider())
    file = listed(root)["red.jpg"]
    assert file["scanned"] is False and file["retry"] is True and file["reason"]

    from mediamind.core.libraries import LibraryRegistry

    registry = LibraryRegistry()
    lib = registry.add(root)
    registry.set_watched(lib.id, True, True)
    started: list[list[str]] = []
    sweeper = rescan.Sweeper(registry, lambda _lib, paths: started.append(paths))
    assert sweeper.round() is True and started == []  # no full scan of this folder yet: left to the user
    from conftest import insert

    conn = open_library_db(root)
    insert(conn, "INSERT INTO watch_arrivals (path, arrived_at) VALUES (?, ?)", ("red.jpg", 1.0))
    conn.commit()
    conn.close()
    sweeper.round()
    assert started == [["red.jpg"]]  # it arrived while the folder was watched, and the app closed before its faces
    started.clear()

    conn = open_library_db(root)
    conn.execute("DELETE FROM main.watch_arrivals")
    insert(conn, "INSERT INTO scans (id, type, state, started_at, finished_at, params, summary) VALUES (?, ?, ?, ?, ?, ?, ?)",
           ("s1", "faces", "succeeded", 1.0, 2.0, "{}", "{}"))
    conn.commit()
    conn.close()
    sweeper.round()
    assert started == [["red.jpg"]]


def test_half_a_video_is_named_so_and_not_tried_over_and_over(root):
    (root / "half.mp4").write_bytes(b"\x00\x00\x00\x18ftypisom" + bytes(12) + b"\x00\x10\x00\x00mdat" + b"x" * 500)
    long_ago = time.time() - 30 * 24 * 3600  # a download that stopped, not one still on its way
    os.utime(root / "half.mp4", (long_ago, long_ago))
    take_in(root, "half.mp4", None)
    out = rescan.make_rescan_runner(root, ["half.mp4"], FakeColorProvider, PROVIDER)(ctx())
    assert out["unreadable"] == 1
    conn = open_library_db(root)
    assert [u.reason for u in list_unprocessed(conn)] == ["incomplete"]
    conn.close()
    assert listed(root)["half.mp4"]["retry"] is False


def test_a_video_is_looked_at_to_the_end_until_someone_is_found(root, monkeypatch):
    frames = [np.zeros((8, 8, 3), np.uint8)] * 7 + [np.full((8, 8, 3), 200, np.uint8)] + [np.zeros((8, 8, 3), np.uint8)] * 2
    monkeypatch.setattr(engine, "_numbered_frames", lambda *a: enumerate(frames))

    class Late(FakeColorProvider):
        def get_faces(self, frame):
            return super().get_faces(np.full((64, 64, 3), 200, np.uint8)) if frame.any() else []

    (root / "late.mp4").write_bytes(b"x")
    assert engine.extract_file_faces(scanned(root / "late.mp4"), Late()).faces


def test_nothing_found_is_thrown_away_by_a_scan_again(root):
    take_in(root, "red.jpg", FakeColorProvider())
    conn = open_library_db(root)
    before = conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0]
    conn.close()
    rescan.make_rescan_runner(root, ["red.jpg"], NoFaces, PROVIDER)(ctx())
    conn = open_library_db(root)
    assert conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0] == before
    assert conn.execute("SELECT COUNT(*) FROM faces").fetchone()[0] >= 1
    conn.close()
