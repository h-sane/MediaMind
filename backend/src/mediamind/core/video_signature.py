"""Video fingerprints: the same video in another encoding (re-encoded, resized,
lower quality, another container) has different bytes, so the exact hash misses it.

A fingerprint is the duration, the picture size, and a 64-bit perceptual hash
(the one used for pictures) of the frame shown at 0%, 50% and 90% of the video.
Two videos are the same when their durations agree and every frame both have
is within MAX_FRAME_DISTANCE bits.

Why these choices (measured on 2,961 real Telegram videos, s118 handoff):
- Frames are taken at the same instant in both videos. Keyframes alone are
  cheaper, but two encodes put keyframes at different instants and found only
  10 of 30 re-encoded copies; same-instant frames found 30 of 30, with 0 of 500
  different same-length pairs matching (copies differ by <= 4 bits, different
  videos by >= 14).
- PyAV decodes in-process (no ffmpeg process per video) with the deblocking
  filter skipped, which halves decode time and does not change a 32x32 hash.
  Three sample points cost about 5 minutes for the folder above, once; the
  fingerprint is cached, so a rescan reads only changed videos.
- Frames that are almost one colour (black intros, fades) say nothing and are
  ignored. A clip with only one telling frame must match more closely.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass
from pathlib import Path

SAMPLE_POINTS = (0.0, 0.5, 0.9)
MAX_FRAME_DISTANCE = 8
SINGLE_FRAME_DISTANCE = 6
_UNIFORM_STD = 8.0  # grey-level spread below which a frame is "one colour"
_VERSION = "v1"


@dataclass(frozen=True)
class VideoSignature:
    duration: float
    width: int  # as displayed (rotation applied)
    height: int
    frames: tuple[int | None, ...]  # one hash per SAMPLE_POINTS entry; None = one colour or unread


def compute(path: Path) -> VideoSignature:
    """Raises on a file with no readable video stream or no duration."""
    import av
    import imagehash
    import numpy as np
    from PIL import Image

    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        stream.thread_count = 1  # parallelism comes from the caller's pool
        stream.codec_context.options = {"skip_loop_filter": "all", "flags2": "+fast"}
        tb = stream.time_base
        if stream.duration:
            duration = float(stream.duration * tb)
        else:
            duration = float(container.duration or 0) / av.time_base
        if duration <= 0:
            raise ValueError("the video has no duration")
        width, height = stream.codec_context.width, stream.codec_context.height
        frames: list[int | None] = []
        for point in SAMPLE_POINTS:
            target = duration * point
            container.seek(int(target / tb) if target > 0 else 0, stream=stream, backward=True)
            value = None
            for frame in container.decode(stream):
                if frame.pts is not None and float(frame.pts * tb) < target - 0.02:
                    continue
                grey = frame.to_ndarray(format="gray", width=32, height=32)
                turns = (frame.rotation or 0) // 90
                if turns:
                    grey = np.rot90(grey, turns)
                    if turns % 2:
                        width, height = stream.codec_context.height, stream.codec_context.width
                if grey.std() >= _UNIFORM_STD:
                    value = int(str(imagehash.phash(Image.fromarray(grey))), 16)
                break
            frames.append(value)
    return VideoSignature(duration, width, height, tuple(frames))


def encode(sig: VideoSignature | None) -> str:
    """Cache text; "x" marks a video that could not be read, so it is not retried every scan."""
    if sig is None:
        return f"{_VERSION}:x"
    hashes = ",".join("-" if h is None else f"{h:016x}" for h in sig.frames)
    return f"{_VERSION}:{sig.duration:.3f}:{sig.width}:{sig.height}:{hashes}"


def decode(text: str) -> VideoSignature | None:
    """None for an unreadable marker; raises ValueError for text from another version."""
    parts = text.split(":")
    if parts[0] != _VERSION:
        raise ValueError("fingerprint from another version")
    if parts[1] == "x":
        return None
    frames = tuple(None if h == "-" else int(h, 16) for h in parts[4].split(","))
    if len(frames) != len(SAMPLE_POINTS):
        raise ValueError("fingerprint with other sample points")
    return VideoSignature(float(parts[1]), int(parts[2]), int(parts[3]), frames)


def _durations_close(a: float, b: float) -> bool:
    return abs(a - b) <= max(0.5, 0.03 * max(a, b))


def same_video(a: VideoSignature, b: VideoSignature) -> bool:
    if not _durations_close(a.duration, b.duration):
        return False
    both = [(x, y) for x, y in zip(a.frames, b.frames) if x is not None and y is not None]
    if not both:
        return False
    limit = MAX_FRAME_DISTANCE if len(both) >= 2 else SINGLE_FRAME_DISTANCE
    return all((x ^ y).bit_count() <= limit for x, y in both)


def matching_pairs(sigs: list[VideoSignature]) -> list[tuple[int, int]]:
    """Index pairs of the same video. Only videos of about the same length are compared."""
    # ponytail: pairwise inside each duration window; fine for thousands of videos per window.
    order = sorted(range(len(sigs)), key=lambda i: sigs[i].duration)
    durations = [sigs[i].duration for i in order]
    pairs = []
    for pos, i in enumerate(order):
        end = bisect.bisect_right(durations, durations[pos] + max(0.5, 0.031 * durations[pos]))
        for j in order[pos + 1:end]:
            if same_video(sigs[i], sigs[j]):
                pairs.append((i, j))
    return pairs
