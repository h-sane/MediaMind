import os
import time
from pathlib import Path

import av
import numpy as np

from mediamind.core import dedupe, video_signature
from mediamind.core.dedupe import find_duplicates
from mediamind.core.scanner import scan_folder
from mediamind.store.db import open_library_db


def _picture(seed: int | None):
    if seed is None:
        return np.zeros((120, 160, 3), np.uint8)
    blocks = np.random.default_rng(seed).integers(0, 255, (6, 8, 3), dtype=np.uint8)
    return np.kron(blocks, np.ones((20, 20, 1), np.uint8))


def _video(path: Path, seed: int | None, size=(160, 120), gop=30, bit_rate=800_000, frames=90, then_seed=None) -> Path:
    """A 3 s clip of a blocky picture sliding sideways; seed None = all black. With `then_seed`,
    another picture from the 4th second on (a video that starts like another and goes elsewhere)."""
    w, h = size
    base, later = _picture(seed), _picture(then_seed) if then_seed is not None else None
    path.parent.mkdir(parents=True, exist_ok=True)
    with av.open(str(path), "w") as out:
        stream = out.add_stream("mpeg4", rate=30)
        stream.width, stream.height, stream.pix_fmt = w, h, "yuv420p"
        stream.gop_size, stream.bit_rate = gop, bit_rate
        for k in range(frames):
            picture = later if later is not None and k >= 90 else base
            frame = av.VideoFrame.from_ndarray(np.roll(picture, k, axis=1), format="rgb24").reformat(width=w, height=h)
            out.mux(stream.encode(frame))
        out.mux(stream.encode())
    return path


def _library(root: Path) -> None:
    _video(root / "a" / "original.mp4", 1)
    _video(root / "b" / "forwarded.mp4", 1, size=(80, 60), gop=12, bit_rate=150_000)  # same video, re-encoded
    _video(root / "a" / "other.mp4", 2)  # different video, same length
    _video(root / "a" / "black.mp4", None)
    _video(root / "a" / "black2.mp4", None, bit_rate=300_000)  # other bytes; nothing to compare, so no match
    (root / "a" / "broken.mp4").write_bytes(os.urandom(4096))


def _groups(root: Path, conn=None):
    files = list(scan_folder(root))
    return find_duplicates(files, conn=conn, library_root=root if conn else None)


def test_reencoded_video_groups_as_lookalike_only(tmp_path):
    _library(tmp_path)
    groups = _groups(tmp_path)
    assert len(groups) == 1
    g = groups[0]
    assert g.match == "near"
    assert sorted(f.path.name for f in g.files) == ["forwarded.mp4", "original.mp4"]
    assert all(f.identity.startswith("vhash:") for f in g.files)
    keeper = next(f for f in g.files if f.is_best)
    assert keeper.path.name == "original.mp4"  # the larger picture stays


def test_fingerprints_are_cached(tmp_path, monkeypatch):
    _library(tmp_path)
    conn = open_library_db(tmp_path)
    first = _groups(tmp_path, conn)

    calls = []
    real = video_signature.compute
    monkeypatch.setattr(video_signature, "compute", lambda p: calls.append(p) or real(p))
    assert [len(g.files) for g in _groups(tmp_path, conn)] == [len(g.files) for g in first]
    assert calls == []  # the broken file is remembered as unreadable too

    changed = tmp_path / "b" / "forwarded.mp4"
    os.utime(changed, (changed.stat().st_atime, changed.stat().st_mtime + 10))
    _groups(tmp_path, conn)
    assert [p.name for p in calls] == ["forwarded.mp4"]
    conn.close()


def test_environment_failures_are_retried(tmp_path, monkeypatch):
    _video(tmp_path / "a.mp4", 1)
    conn = open_library_db(tmp_path)
    calls = []

    def missing_decoder(path):
        calls.append(path)
        raise ImportError("DLL load failed")

    monkeypatch.setattr(video_signature, "compute", missing_decoder)
    _groups(tmp_path, conn)
    _groups(tmp_path, conn)
    assert len(calls) == 2  # not remembered as a broken video
    conn.close()


def test_match_rule():
    sig = video_signature.VideoSignature
    a = sig(10.0, 1280, 720, (0b1011, 0xFF00, 0x1234))
    assert video_signature.same_video(a, sig(10.2, 640, 360, (0b1010, 0xFF01, 0x1235)))
    assert not video_signature.same_video(a, sig(12.0, 640, 360, a.frames))  # other length
    assert not video_signature.same_video(a, sig(10.0, 640, 360, (0b1011, 0xFF00, 0xFFFF_FFFF)))  # one frame differs
    assert not video_signature.same_video(a, sig(10.0, 640, 360, (None, None, None)))  # nothing to compare
    assert video_signature.decode(video_signature.encode(a)) == a
    assert video_signature.decode(video_signature.encode(None)) is None


def test_longer_versions_group_and_the_longest_is_kept(tmp_path):
    _video(tmp_path / "clip.mp4", 5, size=(320, 240), bit_rate=2_000_000)  # 3 s, the sharpest
    _video(tmp_path / "longer.mp4", 5, frames=180)  # 6 s, starts with the whole clip
    _video(tmp_path / "longest.mp4", 5, size=(80, 60), frames=270)  # 9 s
    _video(tmp_path / "other.mp4", 6, frames=180)  # another video
    groups = _groups(tmp_path)
    assert len(groups) == 1
    g = groups[0]
    assert g.match == "longer"
    assert sorted(f.path.name for f in g.files) == ["clip.mp4", "longer.mp4", "longest.mp4"]
    assert next(f for f in g.files if f.is_best).path.name == "longest.mp4"  # length beats picture size


def test_videos_that_only_start_alike_stay_apart(tmp_path):
    _video(tmp_path / "intro.mp4", 5)  # 3 s
    _video(tmp_path / "goes_left.mp4", 5, frames=180, then_seed=7)  # starts with the intro, then differs
    _video(tmp_path / "goes_right.mp4", 5, frames=180, then_seed=8)
    _video(tmp_path / "copy_of_right.mp4", 5, frames=180, then_seed=8, bit_rate=300_000)
    groups = _groups(tmp_path)
    assert [sorted(f.path.name for f in g.files) for g in groups] == [["copy_of_right.mp4", "goes_right.mp4"]]
    assert groups[0].match == "exact"  # the encoder writes the same packets for both rates


def test_longer_rule():
    sig = video_signature.VideoSignature
    short = sig(10.0, 640, 360, (0xF0F0, 0xFF00, 0x1234))
    long = sig(30.0, 640, 360, (0xF0F1, 0xAAAA, 0xBBBB))
    assert video_signature.start_pairs([long, short]) == [(1, 0)]
    assert video_signature.continue_times(short) == [5.0, 9.0]
    assert video_signature.continues(short, [0xFF01, 0x1234])
    assert not video_signature.continues(short, [0xFF01, 0xFFFF_0000])
    assert not video_signature.continues(short, [None, None])
    alike = sig(10.1, 640, 360, short.frames)  # same length: same_video's job, not this one
    assert video_signature.start_pairs([short, alike]) == []
    lonely = sig(5.0, 640, 360, (0xF0F0, None, None))  # only a first frame: proves nothing
    assert video_signature.start_pairs([lonely, long]) == []


def test_a_video_that_times_out_is_skipped_for_a_day(tmp_path, monkeypatch):
    _video(tmp_path / "a.mp4", 1)
    conn = open_library_db(tmp_path)
    calls = []

    def stalled(path):
        calls.append(path)
        time.sleep(0.6)

    monkeypatch.setattr(video_signature, "compute", stalled)
    monkeypatch.setattr(dedupe, "_VIDEO_SIGNATURE_TIMEOUT_SECONDS", 0.1)
    _groups(tmp_path, conn)
    _groups(tmp_path, conn)
    assert len(calls) == 1  # the second scan does not wait for it again

    monkeypatch.setattr(dedupe, "_SLOW_VIDEO_RETRY_SECONDS", 0)
    _groups(tmp_path, conn)
    assert len(calls) == 2  # after the wait it is tried once more
    conn.close()
