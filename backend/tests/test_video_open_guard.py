"""Opening a video never waits without end: not when its drive doesn't answer (a locked vault),
and not behind other opens that hang. Unbounded, these used up every engine worker thread."""

from pathlib import Path

import cv2
import pytest

from mediamind.core import loaders


def _no_open(*a, **k):
    pytest.fail("OpenCV was asked to open the video")


def test_a_video_on_a_drive_that_does_not_answer_is_not_opened(monkeypatch):
    monkeypatch.setattr(loaders, "is_root_reachable", lambda root: False)
    monkeypatch.setattr(cv2, "VideoCapture", _no_open)
    assert list(loaders.sample_video_frames(Path(r"\\vault\share\clip.mp4"), 3)) == []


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
