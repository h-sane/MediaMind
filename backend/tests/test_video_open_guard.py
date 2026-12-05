"""Opening a video never waits without end: not when its drive doesn't answer (a locked vault),
and not behind other opens that hang. Unbounded, these used up every engine worker thread."""

from pathlib import Path

import cv2
import numpy as np
import pytest

from mediamind.core import loaders


def _no_open(*a, **k):
    pytest.fail("OpenCV was asked to open the video")


def test_a_video_on_a_drive_that_does_not_answer_is_not_opened(monkeypatch):
    monkeypatch.setattr(loaders, "is_root_reachable", lambda root: False)
    monkeypatch.setattr(cv2, "VideoCapture", _no_open)
    assert list(loaders.sample_video_frames(Path(r"\\vault\share\clip.mp4"), 3)) == []


def test_a_video_in_a_vault_is_read_although_its_share_root_is_not_a_folder(monkeypatch, tmp_path):
    # A Cryptomator vault's \\server\share\ root says "not a folder" while every folder under it
    # answers; probing the root rejected every video in the vault (2026-12-01).
    clip = tmp_path / "clip.mp4"
    writer = cv2.VideoWriter(str(clip), cv2.VideoWriter_fourcc(*"mp4v"), 5, (32, 32))
    for _ in range(5):
        writer.write(np.zeros((32, 32, 3), np.uint8))
    writer.release()
    monkeypatch.setattr(loaders, "is_root_reachable", lambda root: Path(root) != Path(Path(root).anchor))
    assert len(list(loaders.sample_video_frames(clip, 3))) > 0


def test_a_scan_reads_its_videos_although_the_busy_drive_misses_a_probe(monkeypatch, tmp_path):
    from mediamind.core import reachability
    from mediamind.core.concurrency import TIMED_OUT
    from mediamind.core.faces.engine import _frames_for
    from mediamind.core.scanner import KIND_VIDEO, ScannedFile

    clip = tmp_path / "clip.mp4"
    writer = cv2.VideoWriter(str(clip), cv2.VideoWriter_fourcc(*"mp4v"), 5, (32, 32))
    for _ in range(5):
        writer.write(np.zeros((32, 32, 3), np.uint8))
    writer.release()
    monkeypatch.setattr(reachability, "_cache", {})
    monkeypatch.setattr(reachability, "run_with_timeout", lambda *a, **k: TIMED_OUT)
    assert not reachability.is_root_reachable(tmp_path)  # a probe alone would skip it

    frames = list(_frames_for(ScannedFile(clip, KIND_VIDEO, clip.stat().st_size, 0.0), 3, 1))
    assert len(frames) > 0


def test_a_video_waits_only_a_while_behind_other_opens(monkeypatch):
    monkeypatch.setattr(loaders, "is_root_reachable", lambda root: True)
    monkeypatch.setattr(loaders, "_VIDEO_OPEN_WAIT_SECONDS", 0.1)
    monkeypatch.setattr(cv2, "VideoCapture", _no_open)
    taken = [loaders._VIDEO_OPENS.acquire(timeout=1) for _ in range(3)]
    try:
        assert all(taken)
        assert list(loaders.sample_video_frames(Path("clip.mp4"), 3)) == []
    finally:
        for _ in taken:
            loaders._VIDEO_OPENS.release()


def test_a_scan_holding_every_scan_open_does_not_hold_up_a_thumbnail(monkeypatch):
    opened: list[str] = []

    class _Closed:
        def isOpened(self):
            return False

        def release(self):
            pass

    monkeypatch.setattr(loaders, "is_root_reachable", lambda root: True)
    monkeypatch.setattr(loaders, "_VIDEO_OPEN_WAIT_SECONDS", 0.1)
    monkeypatch.setattr(cv2, "VideoCapture", lambda p: opened.append(p) or _Closed())
    held = [loaders.SCAN_VIDEO_OPENS.acquire(timeout=1) for _ in range(2)]
    try:
        assert all(held)
        assert list(loaders.sample_video_frames(Path("scan.mp4"), 1, loaders.SCAN_VIDEO_OPENS)) == []
        assert opened == []  # the scan's own gate is full: it waits
        list(loaders.sample_video_frames(Path("thumb.mp4"), 1))
        assert opened == ["thumb.mp4"]  # the window's gate is untouched
    finally:
        for _ in held:
            loaders.SCAN_VIDEO_OPENS.release()
