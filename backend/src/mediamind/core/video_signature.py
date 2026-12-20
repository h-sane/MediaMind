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

Longer versions: a video that starts with the whole of a shorter one (the same clip
extended, or the short one trimmed from it). Their first frames agree; the longer
video is then read at the moments of the shorter one's other sample frames. On the
2,891-video folder above, 29 pairs of different lengths shared a first frame: in the
13 true longer versions those frames differed by <= 6 bits, in the 16 that only
share an intro by >= 14. A version with something added before the start, or a
clip cut from the middle, is not found (that needs sliding alignment).

The same video data in two files: an app that saves a video twice (a messenger forwarding it)
writes a new creation date into the header, so the bytes differ although nothing was encoded
again. `stream` is a digest of what the file carries: the codec settings, the size and time of
every frame and sound packet (the table in the file's header) and three packets' own bytes. Equal
digests on videos whose frames also match are the same video, an exact copy. It reads a few
hundred KB, not the file.
"""

from __future__ import annotations

import hashlib
import struct
import time

import bisect
from dataclasses import dataclass, replace
from pathlib import Path

from mediamind.core.shared_open import open_shared
from mediamind.core.untrusted import VIDEO_FORMATS

SAMPLE_POINTS = (0.0, 0.5, 0.9)
MAX_FRAME_DISTANCE = 8
SINGLE_FRAME_DISTANCE = 6
START_DISTANCE = 4  # first frames this close make videos of other lengths worth reading again
_UNIFORM_STD = 8.0  # grey-level spread below which a frame is "one colour"
_VERSION = "v1"


@dataclass(frozen=True)
class VideoSignature:
    duration: float
    width: int  # as displayed (rotation applied)
    height: int
    frames: tuple[int | None, ...]  # one hash per SAMPLE_POINTS entry; None = one colour or unread
    stream: str | None = None  # digest of the video data; "" = this file has no table to tell; None = not read yet


def compute(path: Path) -> VideoSignature:
    """Raises on a file with no readable video stream or no duration."""
    import av

    container, stream = _open(path)
    with container:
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
            value, turns = _frame_hash(container, stream, duration * point)
            if turns % 2:
                width, height = stream.codec_context.height, stream.codec_context.width
            frames.append(value)
        stream_digest = _stream_digest(container, path, duration)
    return VideoSignature(duration, width, height, tuple(frames), stream_digest)


def with_stream(path: Path, sig: VideoSignature) -> VideoSignature:
    """`sig` with its `stream` read, for a fingerprint taken before there was one."""
    container, _ = _open(path)
    with container:
        return replace(sig, stream=_stream_digest(container, path, sig.duration))


def same_stream(a: VideoSignature, b: VideoSignature) -> bool:
    return bool(a.stream) and a.stream == b.stream


def may_share_stream(a: VideoSignature, b: VideoSignature) -> bool:
    """Worth reading `stream` for: the same length and picture size."""
    return abs(a.duration - b.duration) < 0.05 and (a.width, a.height) == (b.width, b.height)


_MIN_DISTINCT_SIZES = 10  # fewer, and the table of frame sizes could be the same by chance


def _stream_digest(container, path: Path, duration: float) -> str:
    h = hashlib.blake2b(digest_size=16)
    slices: list[tuple[int, int]] = []
    for s in container.streams:
        if s.type not in ("video", "audio"):
            continue
        entries = list(s.index_entries)
        h.update(f"{s.type}:{s.codec_context.name}:{s.time_base}:{len(entries)}:".encode())
        h.update(bytes(s.codec_context.extradata or b""))
        for e in entries:
            h.update(struct.pack("<qq", e.timestamp or 0, e.size))
        if s.type == "video" and not slices:
            # A table of part of the video (fragmented files) or without sizes proves nothing.
            if len({e.size for e in entries}) < _MIN_DISTINCT_SIZES \
                    or max(e.timestamp for e in entries) * float(s.time_base) < 0.9 * duration - 1:
                return ""
            slices = [(entries[int((len(entries) - 1) * p)].pos, entries[int((len(entries) - 1) * p)].size)
                      for p in (0.1, 0.5, 0.9)]
    with open_shared(path) as fh:
        for pos, size in slices:
            fh.seek(pos)
            h.update(fh.read(size))
    return h.hexdigest() if slices else ""


def _open(path: Path):
    import av

    container = av.open(str(path), options={"format_whitelist": VIDEO_FORMATS})
    stream = container.streams.video[0]
    stream.thread_count = 1  # parallelism comes from the caller's pool
    stream.codec_context.options = {"skip_loop_filter": "all", "flags2": "+fast"}
    return container, stream


def _frame_hash(container, stream, target: float) -> tuple[int | None, int]:
    """Hash of the frame shown at `target` seconds (None when it is one colour) and its quarter turns."""
    import imagehash
    import numpy as np
    from PIL import Image

    tb = stream.time_base
    container.seek(int(target / tb) if target > 0 else 0, stream=stream, backward=True)
    for frame in container.decode(stream):
        if frame.pts is not None and float(frame.pts * tb) < target - 0.02:
            continue
        grey = frame.to_ndarray(format="gray", width=32, height=32)
        turns = (frame.rotation or 0) // 90
        if turns:
            grey = np.rot90(grey, turns)
        if grey.std() < _UNIFORM_STD:
            return None, turns
        return int(str(imagehash.phash(Image.fromarray(grey))), 16), turns
    return None, 0


def hashes_at(path: Path, times: list[float]) -> list[int | None]:
    """Frame hashes at the given seconds, read like a fingerprint's frames."""
    container, stream = _open(path)
    with container:
        return [_frame_hash(container, stream, t)[0] for t in times]


def encode(sig: VideoSignature | None) -> str:
    """Cache text; "x" marks a video that could not be read, so it is not retried every scan."""
    if sig is None:
        return f"{_VERSION}:x"
    hashes = ",".join("-" if h is None else f"{h:016x}" for h in sig.frames)
    text = f"{_VERSION}:{sig.duration:.3f}:{sig.width}:{sig.height}:{hashes}"
    return text if sig.stream is None else f"{text}:{sig.stream}"


def encode_slow() -> str:
    """Cache text for a video that timed out: it is skipped until a day has passed or the file changes."""
    return f"{_VERSION}:slow:{int(time.time())}"


def slow_since(text: str) -> float | None:
    """When a "too slow" marker was written, or None for any other cache text."""
    parts = text.split(":")
    if len(parts) == 3 and parts[0] == _VERSION and parts[1] == "slow":
        try:
            return float(parts[2])
        except ValueError:
            return 0.0
    return None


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
    return VideoSignature(float(parts[1]), int(parts[2]), int(parts[3]), frames, parts[5] if len(parts) > 5 else None)


def durations_close(a: float, b: float) -> bool:
    return abs(a - b) <= max(0.5, 0.03 * max(a, b))


def same_video(a: VideoSignature, b: VideoSignature) -> bool:
    if not durations_close(a.duration, b.duration):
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


def start_pairs(sigs: list[VideoSignature]) -> list[tuple[int, int]]:
    """(shorter, longer) index pairs of other lengths whose first frames agree: the longer one may
    continue the shorter one. Confirm with continues() on frames read at continue_times()."""
    import numpy as np

    # ponytail: O(n^2) vectorised over first frames, like the picture look-alikes in dedupe.
    idx = [i for i, s in enumerate(sigs) if s.frames[0] is not None]
    if len(idx) < 2:
        return []
    bits = np.array([sigs[i].frames[0] for i in idx], dtype=np.uint64)
    pairs = []
    for a in range(len(idx) - 1):
        for b in np.nonzero(np.bitwise_count(bits[a + 1:] ^ bits[a]) <= START_DISTANCE)[0]:
            i, j = idx[a], idx[a + 1 + int(b)]
            if durations_close(sigs[i].duration, sigs[j].duration):
                continue
            short, long = (i, j) if sigs[i].duration < sigs[j].duration else (j, i)
            if any(h is not None for h in sigs[short].frames[1:]):  # the first frame alone proves nothing
                pairs.append((short, long))
    return pairs


def continue_times(short: VideoSignature) -> list[float]:
    """Where to read the longer video: the moments of the shorter one's later sample frames."""
    return [short.duration * point for point in SAMPLE_POINTS[1:]]


def continues(short: VideoSignature, frames_in_long: list[int | None]) -> bool:
    """Whether the longer video, read at continue_times(short), shows the shorter one's frames."""
    both = [(x, y) for x, y in zip(short.frames[1:], frames_in_long) if x is not None and y is not None]
    return bool(both) and all((x ^ y).bit_count() <= MAX_FRAME_DISTANCE for x, y in both)
