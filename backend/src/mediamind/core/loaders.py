"""Robust media decoding: images (incl. HEIC/AVIF), GIFs, and videos.

Ported from V0 `sort_media.py`. Guarantees preserved:
- unicode-path-safe (cv2 -> np.fromfile+imdecode -> PIL fallback chain)
- a file that cannot be decoded yields no frames; it is NEVER an exception
  that escapes to the caller and never a lost file (callers route it to a
  visible holding area).

cv2/PIL are imported lazily so that importing this module stays cheap and
model-free test runs don't pay OpenCV startup costs until needed.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Iterator

import numpy as np

from mediamind.core.reachability import is_root_reachable
from mediamind.core.video_file import is_truncated, positions_with_data

logger = logging.getLogger(__name__)

_HEIF_REGISTERED = False

# Cap for videos that don't report a frame count (V0 behavior).
_MAX_SEQUENTIAL_FRAMES = 6000

# OpenCV can wait without end opening a video whose drive went away (a locked vault), and other
# opens queue behind it: with no limit, thumbnail requests used up every worker thread and the
# engine stopped answering (2026-12-01). At most this many opens at once; the rest wait a while.
_VIDEO_OPENS = threading.BoundedSemaphore(3)
# Scans open videos through their own, smaller gate, so a scan on a slow drive can never take
# the opens the window's thumbnails need (docs/WORK_SCHEDULING.md, P0 is never queued behind P2).
SCAN_VIDEO_OPENS = threading.BoundedSemaphore(2)
_VIDEO_OPEN_WAIT_SECONDS = 30


def _register_heif() -> None:
    global _HEIF_REGISTERED
    if _HEIF_REGISTERED:
        return
    try:
        import pillow_heif

        pillow_heif.register_heif_opener()
    except ImportError:
        pass  # HEIC just won't decode; those files stay safe, just unprocessed.
    _HEIF_REGISTERED = True


def load_image(path: Path) -> np.ndarray | None:
    """Return a BGR ndarray, or None if the file can't be decoded."""
    import cv2

    img = cv2.imread(str(path))
    if img is None:
        try:
            data = np.fromfile(str(path), dtype=np.uint8)
            img = cv2.imdecode(data, cv2.IMREAD_COLOR)
        except Exception:
            img = None
    if img is None:
        _register_heif()
        try:
            from PIL import Image

            with Image.open(str(path)) as im:
                img = np.ascontiguousarray(np.array(im.convert("RGB"))[:, :, ::-1])
        except Exception:
            img = None
    return img


def sample_gif_frames(path: Path, n: int) -> Iterator[np.ndarray]:
    """Yield up to `n` evenly spaced BGR frames from a GIF."""
    try:
        from PIL import Image

        with Image.open(str(path)) as im:
            total = getattr(im, "n_frames", 1)
            # Only the sampled frames are converted: a small GIF can declare thousands of huge ones.
            frames = []
            for i in sorted(set(np.linspace(0, total - 1, min(n, total)).astype(int).tolist())):
                im.seek(i)
                frames.append(im.convert("RGB"))
    except Exception:
        return
    for frame in frames:
        yield np.ascontiguousarray(np.array(frame)[:, :, ::-1])


def sample_video_frames(path: Path, n: int, opens: threading.BoundedSemaphore = _VIDEO_OPENS) -> Iterator[np.ndarray]:
    """Yield up to `n` evenly spaced BGR frames from a video. Nothing when its drive doesn't
    answer or other videos are being opened for too long. `opens`: the gate to wait at
    (SCAN_VIDEO_OPENS for scans)."""
    import cv2

    # The video's own folder, not the drive root: a vault's \\server\share\ root is never a folder.
    if not is_root_reachable(Path(path).parent):
        logger.warning("Video %s not read: its folder doesn't answer", Path(path).name)
        return
    if not opens.acquire(timeout=_VIDEO_OPEN_WAIT_SECONDS):
        logger.warning("Video %s not read: other videos took over %d s to open", Path(path).name, _VIDEO_OPEN_WAIT_SECONDS)
        return
    try:
        cap = cv2.VideoCapture(str(path))
    finally:
        opens.release()
    if not cap.isOpened():
        cap.release()
        logger.warning("Video %s not read: OpenCV could not open it", Path(path).name)
        return
    try:
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        got = False
        if total > 0:
            # In a cut-off file nothing after the first unreadable position is there either, and
            # each further try costs OpenCV tens of seconds of searching.
            truncated = is_truncated(path)
            wanted = sorted(set(np.linspace(0, total - 1, min(n, total)).astype(int).tolist()))
            fps = cap.get(cv2.CAP_PROP_FPS) or 0
            if truncated and fps > 0:
                wanted = wanted[:max(1, positions_with_data(path, [i / fps for i in wanted]))]
                logger.warning("Video %s is cut off: reading the %d position(s) that are there", Path(path).name, len(wanted))
            for idx in wanted:
                cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                ok, frame = cap.read()
                if ok and frame is not None:
                    got = True
                    yield frame
                elif truncated:
                    break
        if not got:
            # Unknown length, or a stream that cannot seek (some .ts files): read from the start.
            # Every step-th frame is kept and the step doubles when full, so at most 2n are held.
            if total > 0:
                cap.release()
                cap = cv2.VideoCapture(str(path))
            frames: list[np.ndarray] = []
            step, seen = 1, 0
            ok, frame = cap.read()
            while ok and seen < _MAX_SEQUENTIAL_FRAMES:
                if seen % step == 0:
                    frames.append(frame)
                    if len(frames) >= 2 * max(n, 1):
                        frames, step = frames[::2], step * 2
                seen += 1
                ok, frame = cap.read()
            if frames:
                for i in sorted(set(np.linspace(0, len(frames) - 1, min(n, len(frames))).astype(int).tolist())):
                    yield frames[i]
    finally:
        cap.release()
