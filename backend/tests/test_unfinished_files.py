"""A file is scanned only once it is finished, and an empty file is never anyone's duplicate."""

import io
import os
import sqlite3
import sys

import numpy as np
import pytest
from PIL import Image

from mediamind.core import dedupe
from mediamind.core.hashing import hash_file
from mediamind.core.scanner import scan_folder
from mediamind.core.video_file import unfinished
from mediamind.core.watcher_settle import SettleTracker
from mediamind.store import fingerprints


def _box(kind: bytes, body: int, declared: int | None = None) -> bytes:
    return (8 + (body if declared is None else declared)).to_bytes(4, "big") + kind + b"\x01" * body


def _picture(fmt: str) -> bytes:
    out = io.BytesIO()
    px = np.random.default_rng(3).integers(0, 255, (240, 320, 3), dtype=np.uint8)
    Image.fromarray(px).save(out, fmt)
    return out.getvalue()


WHOLE_MP4 = _box(b"ftyp", 8) + _box(b"mdat", 4000) + _box(b"moov", 200)


@pytest.mark.parametrize("name,data", ids=lambda v: v if isinstance(v, str) else "data", argvalues=[
    ("empty.mp4", b""),
    ("preallocated.mp4", bytes(50_000)),
    ("streaming.mp4", _box(b"ftyp", 8) + _box(b"mdat", 900, declared=4000)),
    ("no-index-yet.mp4", _box(b"ftyp", 8) + _box(b"mdat", 4000)),
    ("header-only.mp4", _box(b"ftyp", 8)),
    ("half.jpg", _picture("JPEG")[: len(_picture("JPEG")) // 2]),
    ("half.png", _picture("PNG")[: len(_picture("PNG")) // 2]),
    ("half.webp", _picture("WEBP")[: len(_picture("WEBP")) // 2]),
    ("first-bytes.jpg", _picture("JPEG")[:20]),
    ("cut chat clip.gif", _box(b"ftyp", 8) + _box(b"moov", 200) + _box(b"mdat", 900, declared=4000)),
    ("chat clip without its index.gif", _box(b"ftyp", 8) + _box(b"mdat", 4000)),
    ("half.gif", _picture("GIF")[: len(_picture("GIF")) // 2]),
    ("short.avi", b"RIFF" + (90_000).to_bytes(4, "little") + b"AVI " + b"\x01" * 500),
    ("short.webm", b"\x1a\x45\xdf\xa3\x84\x01\x01\x01\x01\x18\x53\x80\x67\x41\x00" + b"\x01" * 40),
])
def test_an_unfinished_file_is_recognised(tmp_path, name, data):
    path = tmp_path / name
    path.write_bytes(data)
    assert unfinished(path)


@pytest.mark.parametrize("name,data", ids=lambda v: v if isinstance(v, str) else "data", argvalues=[
    ("whole.mp4", WHOLE_MP4),
    ("faststart.mov", _box(b"ftyp", 8) + _box(b"moov", 200) + _box(b"mdat", 4000)),
    ("whole.jpg", _picture("JPEG")),
    ("motion-photo.jpg", _picture("JPEG") + WHOLE_MP4),
    ("whole.png", _picture("PNG")),
    ("whole.webp", _picture("WEBP")),
    ("whole.gif", _picture("GIF")),
    ("chat clip.gif", WHOLE_MP4),  # an MP4 a chat app named .gif
    ("sticker.gif", _picture("WEBP")),
    ("whole.avi", b"RIFF" + (504).to_bytes(4, "little") + b"AVI " + b"\x01" * 500),
    ("whole.webm", b"\x1a\x45\xdf\xa3\x84\x01\x01\x01\x01\x18\x53\x80\x67\x41\x00" + b"\x01" * 256),
])
def test_a_finished_file_is_recognised(tmp_path, name, data):
    path = tmp_path / name
    path.write_bytes(data)
    assert unfinished(path) is None


def _tracker(path):
    clock = [0.0]
    tracker = SettleTracker(settle_seconds=2, clock=lambda: clock[0])
    tracker.hold("lib", [str(path)])

    def at(t):
        clock[0] = t
        return tracker.release()
    return at


def test_a_streaming_download_is_released_only_when_the_last_byte_is_in(tmp_path):
    video = tmp_path / "clip.mp4"
    at, t = _tracker(video), 0.0
    for end in (0, 16, 900, 2500, len(WHOLE_MP4) - 1):
        video.write_bytes(WHOLE_MP4[:end])
        os.utime(video, (1000 + end, 1000 + end))
        assert at(t) == {}
        assert at(t + 30) == {}  # it pauses far longer than the settle time
        t += 60
    video.write_bytes(WHOLE_MP4)
    assert at(t) == {}
    assert at(t + 3) == {"lib": [str(video)]}


def test_an_empty_file_is_never_released(tmp_path):
    empty = tmp_path / "placeholder.jpg"
    empty.touch()
    at = _tracker(empty)
    assert at(0) == {} and at(3) == {} and at(10 * 24 * 3600) == {}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows share modes")
def test_a_file_another_program_is_still_writing_waits(tmp_path):
    video = tmp_path / "held.mp4"
    with open(video, "wb") as writer:
        writer.write(WHOLE_MP4)
        writer.flush()
        at = _tracker(video)
        assert at(0) == {} and at(30) == {}
    assert (at(31) or at(60)) == {"lib": [str(video)]}


def test_empty_files_are_not_copies_of_each_other(tmp_path):
    a, b = tmp_path / "a.mp4", tmp_path / "b.mp4"
    a.touch(), b.touch()
    gp = sqlite3.connect(":memory:")
    gp.row_factory = sqlite3.Row
    gp.execute("CREATE TABLE fingerprints (path, library_id, content_hash, size, phash)")
    gp.execute("INSERT INTO fingerprints VALUES (?, 'x', ?, 0, NULL)", (str(a), hash_file(a)))
    assert fingerprints.find_copies(gp, [fingerprints.Arrival(str(b), hash_file(b), 0, None, "x")]) == []


def test_a_duplicate_check_does_not_group_empty_files(tmp_path):
    for name in ("a.mp4", "b.mp4", "c.jpg", "d.jpg"):
        (tmp_path / name).touch()
    assert dedupe.find_duplicates(list(scan_folder(tmp_path))) == []
