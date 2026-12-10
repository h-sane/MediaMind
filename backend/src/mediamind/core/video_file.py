"""Is a video file all there? A download or copy still being written, or one that was cut off."""

from __future__ import annotations

import os
from pathlib import Path

_BOXED = {".mp4", ".mov", ".m4v", ".3gp"}
_FIRST_BOXES = {b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"pnot"}


def is_truncated(path: Path | str) -> bool:
    """True when an MP4-family file declares more bytes than it has: each top-level box says
    its own size, so this takes a few small reads and no decoding. False for other formats and
    for anything that cannot be read."""
    if os.path.splitext(str(path))[1].lower() not in _BOXED:
        return False
    try:
        size = os.stat(path).st_size
        offset = 0
        with open(path, "rb", buffering=0) as f:
            while offset < size:
                f.seek(offset)
                head = f.read(16)
                if len(head) < 8 or (offset == 0 and head[4:8] not in _FIRST_BOXES):
                    return False
                length = int.from_bytes(head[:4], "big")
                if length == 1 and len(head) == 16:
                    length = int.from_bytes(head[8:16], "big")
                if length < 8:  # 0: the box runs to the end of the file
                    return False
                if offset + length > size:
                    # Only the pictures or their index running short counts: many whole files
                    # end in a few stray bytes, which read as a huge box of no known kind.
                    return head[4:8] in (b"mdat", b"moov", b"moof")
                offset += length
        return False
    except OSError:
        return False


def positions_with_data(path: Path | str, seconds: list[float]) -> int:
    """How many of these ascending positions a cut-off video really has something at. A jump past
    the end lands on the last full picture again; PyAV says so in milliseconds, where OpenCV
    searches for seconds each time. All of them when PyAV cannot tell."""
    try:
        import av

        with av.open(str(path)) as con:
            stream = con.streams.video[0]
            last = None
            for n, t in enumerate(seconds):
                con.seek(int(t * av.time_base), backward=True)
                packet = next((p for p in con.demux(stream) if p.pts is not None and p.size), None)
                if packet is None or last is not None and packet.pts <= last:
                    return n
                last = packet.pts
    except Exception:
        pass
    return len(seconds)
