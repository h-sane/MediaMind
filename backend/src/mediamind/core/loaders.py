"""Robust media decoding: images (incl. HEIC/AVIF), GIFs, and videos.

Ported from V0 `sort_media.py`. Guarantees preserved:
- unicode-path-safe (whole read -> cv2.imdecode -> PIL fallback chain)
- a file that cannot be decoded yields no frames; it is NEVER an exception
  that escapes to the caller and never a lost file (callers route it to a
  visible holding area).

cv2/PIL are imported lazily so that importing this module stays cheap and
model-free test runs don't pay OpenCV startup costs until needed.
"""

from __future__ import annotations

import io
import logging
import threading
from pathlib import Path
from typing import Iterator, Sequence

import numpy as np

from mediamind.core.reachability import is_root_reachable
from mediamind.core.shared_open import open_shared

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
SCAN_VIDEO_OPENS = threading.BoundedSemaphore(4)
_VIDEO_OPEN_WAIT_SECONDS = 30


def register_heif() -> None:
    global _HEIF_REGISTERED
    if _HEIF_REGISTERED:
        return
    try:
        import pillow_heif

        pillow_heif.register_heif_opener()
    except ImportError:
        pass  # HEIC just won't decode; those files stay safe, just unprocessed.
    _HEIF_REGISTERED = True


def read_whole(path: Path) -> bytes:
    with open_shared(path) as fh:
        return fh.read()


def load_image(path: Path, data: bytes | None = None) -> np.ndarray | None:
    """Return a BGR ndarray, or None if the file can't be decoded. `data`: the file's bytes, when
    they are at hand already."""
    import cv2

    # The whole file in one read: cv2.imread asks for 4 KB at a time.
    if data is None:
        try:
            data = read_whole(path)
        except OSError:
            return None
    try:
        img = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    except Exception:
        img = None
    if img is None:
        register_heif()
        try:
            from PIL import Image

            with Image.open(io.BytesIO(data)) as im:
                img = np.ascontiguousarray(np.array(im.convert("RGB"))[:, :, ::-1])
        except Exception:
            img = None
    if img is None and is_video_inside(path):
        img = next((frame for _, frame in sample_keyframes(path, 3)), None)
    return img


_PICTURE_BRANDS = {b"heic", b"heix", b"heim", b"heis", b"hevc", b"mif1", b"msf1", b"avif", b"avis"}


def is_video_inside(path: Path) -> bool:
    """An MP4 saved under a picture's name, as messengers do with short clips."""
    try:
        with open(path, "rb") as f:
            head = f.read(12)
    except OSError:
        return False
    return head[4:8] == b"ftyp" and head[8:12] not in _PICTURE_BRANDS


def sample_gif_frames(path: Path, n: int) -> Iterator[np.ndarray]:
    """Yield up to `n` evenly spaced BGR frames from a GIF. Chat apps save their "GIFs" as short
    MP4 videos under a .gif name: what Pillow cannot open is read as the video it is."""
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
        yield from sample_video_frames(path, n, SCAN_VIDEO_OPENS)
        return
    for frame in frames:
        yield np.ascontiguousarray(np.array(frame)[:, :, ::-1])


def _open_video(path: Path, opens: threading.BoundedSemaphore):
    """An open capture, or None when its drive doesn't answer, other videos are being opened for
    too long, or OpenCV can't open it."""
    import cv2

    # The video's own folder, not the drive root: a vault's \\server\share\ root is never a folder.
    if not is_root_reachable(Path(path).parent):
        logger.warning("Video %s not read: its folder doesn't answer", Path(path).name)
        return None
    if not opens.acquire(timeout=_VIDEO_OPEN_WAIT_SECONDS):
        logger.warning("Video %s not read: other videos took over %d s to open", Path(path).name, _VIDEO_OPEN_WAIT_SECONDS)
        return None
    try:
        cap = cv2.VideoCapture(str(path))
    finally:
        opens.release()
    if not cap.isOpened():
        cap.release()
        logger.warning("Video %s not read: OpenCV could not open it", Path(path).name)
        return None
    return cap


def video_frames_at(path: Path, n: int, positions, opens: threading.BoundedSemaphore = _VIDEO_OPENS
                    ) -> Iterator[tuple[int, np.ndarray]]:
    """(position, frame) for those positions of `sample_video_frames(path, n)`: one opening and one
    seek each. Reading up to a face's frame took ten seeks across the network."""
    import cv2

    if (cap := _open_video(path, opens)) is None:
        return
    missing = set(positions)
    try:
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total > 0:
            wanted = sorted(set(np.linspace(0, total - 1, min(n, total)).astype(int).tolist()))
            # ponytail: a frame that could not be read shifted the later numbers when they were
            # given out; such a video gets a neighbouring frame here.
            for position in sorted(missing):
                if position >= len(wanted):
                    continue
                cap.set(cv2.CAP_PROP_POS_FRAMES, wanted[position])
                ok, frame = cap.read()
                if ok and frame is not None:
                    missing.discard(position)
                    yield position, frame
    finally:
        cap.release()
    if missing:
        # Past the end, or a video that cannot seek: the whole sequence finds them.
        for position, frame in enumerate(sample_video_frames(path, n, opens)):
            if position in missing:
                yield position, frame


def sample_video_frames(path: Path, n: int, opens: threading.BoundedSemaphore = _VIDEO_OPENS) -> Iterator[np.ndarray]:
    """Yield up to `n` evenly spaced BGR frames from a video. Nothing when its drive doesn't
    answer or other videos are being opened for too long. `opens`: the gate to wait at
    (SCAN_VIDEO_OPENS for scans)."""
    import cv2

    if (cap := _open_video(path, opens)) is None:
        return
    try:
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        got = False
        if total > 0:
            for idx in sorted(set(np.linspace(0, total - 1, min(n, total)).astype(int).tolist())):
                cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                ok, frame = cap.read()
                # Landing far short means the file ends before here (cut off): every later
                # position would cost another long search and give the same picture.
                if got and cap.get(cv2.CAP_PROP_POS_FRAMES) + max(60, total / 20) < idx:
                    break
                if ok and frame is not None:
                    got = True
                    yield frame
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


# Frames from the keyframe sampler are numbered from here: 0 to 9 are the seek-by-frame-number
# sampler above, which faces found before it was replaced still point into.
KEYFRAME_BASE = 100


def sample_keyframes(path: Path, n: int, opens: threading.BoundedSemaphore = _VIDEO_OPENS,
                     only: Sequence[int] | None = None) -> Iterator[tuple[int, np.ndarray]]:
    """(frame number, BGR frame) at `n` evenly spaced times, one seek each: the keyframe before
    the time, decoded alone. A keyframe further back than half a step (short clips) is decoded
    forward to the time instead. `only`: just those positions, giving the same frames again.
    Yields nothing when the file cannot be read this way; the caller then samples it the old way."""
    if not is_root_reachable(Path(path).parent) or not opens.acquire(timeout=_VIDEO_OPEN_WAIT_SECONDS):
        return
    try:
        import av

        con = av.open(str(path))
    except Exception:
        logger.debug("Video %s: no keyframe sampling", Path(path).name, exc_info=True)
        return
    finally:
        opens.release()
    try:
        with con:
            stream = con.streams.video[0]
            stream.thread_type = "AUTO"  # one thread made decoding forward on short clips 3x slower
            if not con.duration:
                return
            duration = con.duration / av.time_base
            start = (con.start_time or 0) / av.time_base
            step = duration / max(n - 1, 1)
            for i in (range(n) if only is None else sorted(only)):
                at = start + min(i * step, max(duration - 0.5, 0.0))
                con.seek(int(at * av.time_base), backward=True)
                packet = next((p for p in con.demux(stream) if p.is_keyframe and p.size), None)
                if packet is None:
                    return
                if packet.pts is not None and at - float(packet.pts * stream.time_base) <= step / 2:
                    codec = stream.codec_context
                    frames = list(codec.decode(packet)) or list(codec.decode(None))
                    codec.flush_buffers()
                    frame = frames[0] if frames else None
                else:
                    con.seek(int(at * av.time_base), backward=True)
                    frame = next((f for f in con.decode(stream) if f.time is None or f.time >= at - 0.05), None)
                if frame is None:
                    return  # the file ends before this time: nothing later is there either
                image = frame.to_ndarray(format="bgr24")
                yield KEYFRAME_BASE + i, np.ascontiguousarray(np.rot90(image, (frame.rotation // 90) % 4))
    except Exception:
        logger.warning("Video %s: keyframe sampling stopped", Path(path).name, exc_info=True)

