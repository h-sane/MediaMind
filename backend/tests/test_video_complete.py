"""A video still arriving is left alone, and one cut off costs no searching."""

from __future__ import annotations

from mediamind.core import watcher_settle
from mediamind.core.video_file import is_truncated, positions_with_data
from mediamind.core.watcher_settle import SettleTracker


def _box(kind: bytes, body: int, declared: int | None = None) -> bytes:
    return (8 + (body if declared is None else declared)).to_bytes(4, "big") + kind + bytes(body)


def test_a_download_that_pauses_is_not_settled(tmp_path, monkeypatch):
    looks = []
    monkeypatch.setattr(watcher_settle, "is_truncated", lambda p: looks.append(p) or is_truncated(p))
    video = tmp_path / "clip.mp4"
    video.write_bytes(_box(b"ftyp", 8) + _box(b"mdat", 100, declared=5000))
    assert is_truncated(video)
    clock = [0.0]
    tracker = SettleTracker(settle_seconds=2, clock=lambda: clock[0])
    tracker.hold("lib", [str(video)])
    monkeypatch.setattr(watcher_settle, "_opens", lambda p: False)  # held by the downloader
    for clock[0] in (0.0, 5.0):
        assert tracker.release() == {}
    assert not looks
    monkeypatch.setattr(watcher_settle, "_opens", lambda p: True)
    for clock[0] in (10.0, 60.0):
        assert tracker.release() == {}
    assert len(looks) == 1  # once for that size, however many passes
    video.write_bytes(_box(b"ftyp", 8) + _box(b"mdat", 5000))
    assert not is_truncated(video)
    tracker.release()
    clock[0] = 70.0
    assert tracker.release() == {"lib": [str(video)]}


def test_a_damaged_video_is_still_read_in_the_end(tmp_path):
    video = tmp_path / "broken.mp4"
    video.write_bytes(_box(b"ftyp", 8) + _box(b"mdat", 100, declared=5000))
    clock = [0.0]
    tracker = SettleTracker(settle_seconds=2, clock=lambda: clock[0])
    tracker.hold("lib", [str(video)])
    tracker.release()
    clock[0] = 601.0
    assert tracker.release() == {"lib": [str(video)]}


def test_a_cut_off_video_is_asked_only_for_what_is_there(tmp_path):
    import av
    import numpy as np

    whole, cut = tmp_path / "whole.mp4", tmp_path / "cut.mp4"
    with av.open(str(whole), "w", options={"movflags": "faststart"}) as out:
        stream = out.add_stream("mpeg4", rate=10)
        stream.width, stream.height, stream.pix_fmt, stream.gop_size = 160, 120, "yuv420p", 10
        noise = np.random.default_rng(0)
        for _ in range(300):
            frame = av.VideoFrame.from_ndarray(noise.integers(0, 255, (120, 160, 3), dtype=np.uint8), "bgr24")
            out.mux(stream.encode(frame))
        out.mux(stream.encode())
    cut.write_bytes(whole.read_bytes()[: whole.stat().st_size // 4])
    positions = [float(s) for s in range(1, 30, 3)]
    assert is_truncated(cut) and not is_truncated(whole)
    assert positions_with_data(whole, positions) == len(positions)
    assert 1 <= positions_with_data(cut, positions) <= 4


def test_stray_bytes_after_a_whole_video_do_not_count(tmp_path):
    video = tmp_path / "tail.mp4"
    video.write_bytes(_box(b"ftyp", 8) + _box(b"mdat", 100) + bytes([200]) * 40)
    assert not is_truncated(video)
