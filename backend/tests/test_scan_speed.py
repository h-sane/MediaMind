"""What keeps a scan of a slow drive short: a picture is read whole, sizes come with a folder's
listing, and every job says where its time went."""

from __future__ import annotations

import os
import re
import shutil
import threading
import time
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from PIL import Image

from mediamind.core import copies, loaders, video_copies
from mediamind.core.jobs import Job, JobContext, JobManager
from mediamind.core.read_ahead import ReadAhead
from mediamind.core.scanner import scan_folder
from test_arrival_summary import _register
from test_copies_elsewhere import _check, client  # noqa: F401 - a fixture
from test_no_repeat_work import _video


def _patterned(mode: str = "RGB") -> Image.Image:
    rng = np.random.default_rng(3)
    small = Image.fromarray(rng.integers(0, 255, (6, 9, 3), dtype=np.uint8))
    return small.resize((90, 60), Image.BICUBIC).convert(mode)


@pytest.mark.parametrize("orientation", range(1, 9))
def test_a_turned_photo_decodes_exactly_as_before(tmp_path, orientation):
    """Stored face boxes are positions in the picture cv2.imread gave."""
    exif = Image.Exif()
    exif[0x0112] = orientation
    path = tmp_path / "turned é.jpg"
    _patterned().save(path, exif=exif)
    plain = tmp_path / "turned.jpg"
    shutil.copy(path, plain)
    before = cv2.imread(str(plain))
    assert before.shape[:2] == ((90, 60) if orientation >= 5 else (60, 90))
    assert np.array_equal(loaders.load_image(path), before)


@pytest.mark.parametrize("name, mode", [("a.png", "RGBA"), ("a.png", "P"), ("a.png", "L"), ("a.jpg", "L"),
                                        ("a.jpg", "CMYK"), ("a.webp", "RGB"), ("a.bmp", "RGB"), ("a.tiff", "RGB")])
def test_other_pictures_decode_exactly_as_before(tmp_path, name, mode):
    path = tmp_path / name
    _patterned(mode).save(path)
    assert np.array_equal(loaders.load_image(path), cv2.imread(str(path)))


def test_a_picture_is_read_once_and_a_bad_one_is_no_error(tmp_path, monkeypatch):
    opened = []
    real = loaders.open_shared
    monkeypatch.setattr(loaders, "open_shared", lambda p: opened.append(p) or real(p))
    monkeypatch.setattr(cv2, "imread", lambda *a: pytest.fail("read in small pieces"))
    _patterned().save(tmp_path / "a.jpg")
    assert loaders.load_image(tmp_path / "a.jpg") is not None and len(opened) == 1
    (tmp_path / "bad.jpg").write_bytes(b"no picture")
    (tmp_path / "empty.jpg").write_bytes(b"")
    for name in ("bad.jpg", "empty.jpg", "gone.jpg"):
        assert loaders.load_image(tmp_path / name) is None


@pytest.mark.skipif(os.name != "nt", reason="only Windows lists sizes for free")
def test_the_copies_step_asks_no_drive_for_the_size_of_one_file(client, tmp_path, monkeypatch):  # noqa: F811
    far, inbox = tmp_path / "KESTREL", tmp_path / "INBOX"
    far_id, inbox_id = _register(client, far), _register(client, inbox)
    _video(far / "clip.mp4", 100)
    shutil.copy2(far / "clip.mp4", inbox / "clip again.mp4")
    _check(client, far_id)
    asked = []
    monkeypatch.setattr(video_copies, "os", SimpleNamespace(path=os.path, stat=lambda p: asked.append(p) or os.stat(p)))
    assert _check(client, inbox_id)["elsewhere"] == 1
    assert asked == []


def test_a_listing_says_the_sizes_and_presence_passes_them_on(tmp_path):
    (tmp_path / "A.bin").write_bytes(b"12345")
    presence = copies.Presence([SimpleNamespace(root=tmp_path)])
    path = str(tmp_path / "A.bin")
    assert presence.size(path) is None  # not listed yet
    assert presence.state(path) == copies.OK
    assert presence.size(path) == (5 if os.name == "nt" else None)
    assert presence.size(str(tmp_path / "gone.bin")) is None


def test_a_file_replaced_by_another_is_no_copy(client, tmp_path):  # noqa: F811
    far, inbox = tmp_path / "KESTREL", tmp_path / "INBOX"
    far_id, inbox_id = _register(client, far), _register(client, inbox)
    _video(far / "clip.mp4", 100)
    shutil.copy2(far / "clip.mp4", inbox / "clip again.mp4")
    _check(client, far_id)
    (far / "clip.mp4").unlink()
    (far / "clip.mp4").write_bytes(b"something else")
    copies._listings.clear()
    assert _check(client, inbox_id)["elsewhere"] == 0


def test_a_job_says_how_long_each_step_took(caplog):
    import asyncio

    def runner(ctx):
        ctx.report_progress(0, 0, "reading")
        time.sleep(0.12)
        ctx.report_progress(1, 2, "detecting")
        ctx.step("something inside it")
        ctx.report_progress(2, 2, "detecting")
        time.sleep(0.12)
        return {}

    loop = asyncio.new_event_loop()
    try:
        manager = JobManager()
        manager.set_event_loop(loop)
        with caplog.at_level("INFO", logger="mediamind.jobs"):
            manager.run_sync("lib", "faces", runner)
    finally:
        loop.close()
    (line,) = [r.getMessage() for r in caplog.records if " steps: " in r.getMessage()]
    took = dict(re.findall(r"(reading|something inside it) ([0-9.]+) s", line))
    assert set(took) == {"reading", "something inside it"} and all(0.1 <= float(s) < 5 for s in took.values())
    assert "MB read" in line and "detecting" not in line  # it took no time under its own name


def test_what_the_copies_step_does_is_on_screen_and_goes_away_after(tmp_path):
    from mediamind.api.routes.scans import _DuplicatesStage

    job = Job(id="j", library_id="l", type="faces", state="running")
    stage = _DuplicatesStage(JobContext(job, threading.Event(), None, None))
    stage.report_progress(9, 9, "hashing", detail="Looking for copies in your other folders: 3 of 40 videos")
    assert (job.phase, job.done, job.total) == ("duplicates", 9, 9) and "3 of 40" in job.detail
    stage.report_progress(9, 9, "hashing", detail="")
    assert job.detail == ""


def test_pictures_on_a_remote_drive_are_waited_for_together_and_videos_are_not(monkeypatch):
    from mediamind.core import drives

    kinds = {"X:": "remote", "D:": "hdd"}
    monkeypatch.setattr(drives, "_workers_by_drive", {})
    monkeypatch.setattr(drives, "_kinds_by_drive", {})
    monkeypatch.setattr(drives, "_drive_kind", lambda path, key: kinds[key])
    monkeypatch.setattr(drives, "drive_key", lambda path: str(path)[:2])
    assert drives.picture_readers("X:/a") == drives.REMOTE_PICTURE_READERS > drives.read_workers("X:/a")
    assert drives.picture_readers("D:/a") == drives.read_workers("D:/a") == drives.HDD_READERS


def test_read_ahead_gives_each_picture_its_own_bytes_and_never_hides_a_bad_one(tmp_path, monkeypatch):
    from mediamind.core import read_ahead

    for i in range(30):
        (tmp_path / f"p{i:02}.jpg").write_bytes(bytes([i]) * 100)
    files = list(scan_folder(tmp_path))
    at_once, most, lock = [0], [0], threading.Lock()

    def slow(path):
        with lock:
            at_once[0] += 1
            most[0] = max(most[0], at_once[0])
        time.sleep(0.02)
        with lock:
            at_once[0] -= 1
        if path.name == "p05.jpg":
            raise OSError("gone")
        return path.read_bytes()

    monkeypatch.setattr(read_ahead, "read_whole", slow)
    reads = ReadAhead(files, 4)
    for f in files:
        reads.fill()
        assert len(reads._reads) <= 8
        got = reads.take(f)
        assert got == (None if f.path.name == "p05.jpg" else f.path.read_bytes())
    assert reads.take(files[0]) is None  # once only
    assert most[0] == 4
    reads.close()


def test_a_face_scan_finds_the_same_with_pictures_read_ahead(tmp_path, monkeypatch):
    from mediamind.core.faces import scan
    from mediamind.providers.fake import FakeColorProvider
    from mediamind.store.db import open_library_db
    from test_no_repeat_work import _Ctx

    root = tmp_path / "pics"
    root.mkdir()
    for i in range(12):
        Image.new("RGB", (64 + i, 64), [(255, 0, 0), (0, 255, 0), (0, 0, 255)][i % 3]).save(root / f"p{i}.png")
    (root / "broken.jpg").write_bytes(b"no picture")
    found = {}
    for name, ahead in (("ahead", ReadAhead), ("in turn", lambda *a: ReadAhead([], 1))):
        monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / name))
        monkeypatch.setattr(scan, "ReadAhead", ahead)
        result = scan.make_face_scan_runner(root, FakeColorProvider, "fake-color")(_Ctx())
        conn = open_library_db(root)
        rows = conn.execute("SELECT f.path, count(*) FROM faces x JOIN files f ON f.id = x.file_id GROUP BY 1 ORDER BY 1").fetchall()
        conn.close()
        found[name] = (result["faces"], result["people"], result["unreadable_files"], [tuple(r) for r in rows])
    assert found["ahead"] == found["in turn"] and found["ahead"][0] == 12
