"""A video still arriving is left alone, one cut off costs no searching, and a sampled frame
can be fetched again by its number."""

from __future__ import annotations

from mediamind.core import watcher_settle
from mediamind.core.loaders import KEYFRAME_BASE, sample_keyframes
from mediamind.core.video_file import is_truncated
from mediamind.core.watcher_settle import SettleTracker


def _box(kind: bytes, body: int, declared: int | None = None) -> bytes:
    return (8 + (body if declared is None else declared)).to_bytes(4, "big") + kind + bytes(body)


def test_a_download_that_pauses_is_not_settled(tmp_path, monkeypatch):
    looks = []
    real = watcher_settle.unfinished
    monkeypatch.setattr(watcher_settle, "unfinished", lambda p: looks.append(p) or real(p))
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
    video.write_bytes(_box(b"ftyp", 8) + _box(b"mdat", 5000) + _box(b"moov", 40))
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
    clock[0] = 0.5 * 3600.0
    assert tracker.release() == {}  # a paused download is left alone for a while
    clock[0] = 2 * 3600.0
    assert tracker.release() == {"lib": [str(video)]}


def _video(path, seconds: int, gop: int):
    import av
    import numpy as np

    with av.open(str(path), "w", options={"movflags": "faststart"}) as out:
        stream = out.add_stream("mpeg4", rate=10)
        stream.width, stream.height, stream.pix_fmt, stream.gop_size = 160, 120, "yuv420p", gop
        for n in range(seconds * 10):
            image = np.full((120, 160, 3), (n * 7) % 250, dtype=np.uint8)
            out.mux(stream.encode(av.VideoFrame.from_ndarray(image, "bgr24")))
        out.mux(stream.encode())


def test_every_sampled_frame_can_be_fetched_again(tmp_path):
    import numpy as np

    for name, gop in (("often.mp4", 10), ("once.mp4", 600)):  # a keyframe a second, and only one
        video = tmp_path / name
        _video(video, 30, gop)
        sampled = list(sample_keyframes(video, 10))
        assert [number for number, _ in sampled] == list(range(KEYFRAME_BASE, KEYFRAME_BASE + 10))
        assert len({int(frame.mean()) for _, frame in sampled}) >= 9  # ten times, ten pictures
        for number, frame in sampled:
            again = next(sample_keyframes(video, 10, only=[number - KEYFRAME_BASE]))
            assert again[0] == number and np.array_equal(again[1], frame)


def test_a_cut_off_video_gives_only_what_is_there(tmp_path):
    whole, cut = tmp_path / "whole.mp4", tmp_path / "cut.mp4"
    _video(whole, 30, 10)
    cut.write_bytes(whole.read_bytes()[: whole.stat().st_size // 4])
    assert is_truncated(cut) and not is_truncated(whole)
    assert 1 <= len(list(sample_keyframes(cut, 10))) <= 4


def test_stray_bytes_after_a_whole_video_do_not_count(tmp_path):
    video = tmp_path / "tail.mp4"
    video.write_bytes(_box(b"ftyp", 8) + _box(b"mdat", 100) + bytes([200]) * 40)
    assert not is_truncated(video)
