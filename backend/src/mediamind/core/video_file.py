"""Is a media file all there? A download or copy still being written, or one that was cut off."""

from __future__ import annotations

import os
from pathlib import Path

from mediamind.core.loaders import is_video_inside
from mediamind.core.shared_open import open_shared

_BOXED = {".mp4", ".mov", ".m4v", ".3gp"}
_FIRST_BOXES = {b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"pnot"}


def _is_boxed(path: Path | str) -> bool:
    """An MP4-family file, by its name or, under a picture's name (a chat app's "GIF"), by its content."""
    ext = os.path.splitext(str(path))[1].lower()
    return ext in _BOXED or (ext in _PICTURES and is_video_inside(Path(path)))


def is_truncated(path: Path | str) -> bool:
    """True when an MP4-family file declares more bytes than it has: each top-level box says
    its own size, so this takes a few small reads and no decoding. False for other formats and
    for anything that cannot be read."""
    if not _is_boxed(path):
        return False
    try:
        size = os.stat(path).st_size
        offset = 0
        with open_shared(path, buffering=0) as f:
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


_EBML = {".mkv", ".webm"}
_PICTURES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}


def unfinished(path: Path | str) -> str | None:
    """Why `path` is not a whole media file (still downloading, or cut off), or None when it is
    whole or its format gives no way to tell."""
    ext = os.path.splitext(str(path))[1].lower()
    try:
        size = os.stat(path).st_size
        if size == 0:
            return "empty"
        with open_shared(path, buffering=0) as f:
            head = f.read(64)
            if not any(head):
                return "only zeros so far"
            if _is_boxed(path):
                if is_truncated(path):
                    return "bytes still missing"
                if head[4:8] in _FIRST_BOXES and not _has_box(f, size, b"moov"):
                    return "its index is not written yet"
                return None
            if ext in _EBML and _ebml_short(head, size):
                return "bytes still missing"
            elif ext == ".avi" and head[:4] == b"RIFF" and int.from_bytes(head[4:8], "little") + 8 > size:
                return "bytes still missing"
            elif ext == ".gif" and head[:3] == b"GIF":
                f.seek(max(0, size - 64))
                if b";" not in f.read(64):
                    return "bytes still missing"
            if ext in _PICTURES:
                f.seek(0)
                return _picture_unfinished(f)
    except OSError:
        return "cannot be read yet"
    return None


def ends_whole(path: Path | str) -> bool:
    """True when a picture's last bytes are the ones its format ends with, so it is all there: no
    need to decode it. False only means that this does not settle it (`unfinished` does)."""
    if os.path.splitext(str(path))[1].lower() not in _PICTURES:
        return False
    try:
        with open_shared(path, buffering=0) as f:
            head = f.read(12)
            size = f.seek(0, os.SEEK_END)
            f.seek(max(0, size - 12))
            tail = f.read(12)
    except OSError:
        return False
    if head[:3] == b"\xff\xd8\xff":
        return tail[-2:] == b"\xff\xd9"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return tail == b"\x00\x00\x00\x00IEND\xaeB`\x82"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return int.from_bytes(head[4:8], "little") + 8 <= size and any(tail)
    return False


def why_not(path: Path | str) -> str:
    """The reason to show (store/unprocessed.REASONS) for a file that was read but could not be decoded."""
    why = unfinished(path)
    return "empty" if why == "empty" else "incomplete" if why and why != "cannot be read yet" else "decode_failed"


def _has_box(f, size: int, kind: bytes) -> bool:
    offset = 0
    while offset + 8 <= size:
        f.seek(offset)
        head = f.read(16)
        if head[4:8] == kind:
            return True
        length = int.from_bytes(head[:4], "big")
        if length == 1 and len(head) == 16:
            length = int.from_bytes(head[8:16], "big")
        if length < 8:
            return False
        offset += length
    return False


def _vint(data: bytes, at: int) -> tuple[int | None, int]:
    """An EBML length at `at`: (value, or None for "unknown", offset after it)."""
    if at >= len(data) or not data[at]:
        return None, len(data)
    width = 9 - data[at].bit_length()
    raw = data[at:at + width]
    if len(raw) < width:
        return None, len(data)
    value = int.from_bytes(raw, "big") & ((1 << (7 * width)) - 1)
    return (None if value == (1 << (7 * width)) - 1 else value), at + width


def _ebml_short(head: bytes, size: int) -> bool:
    if head[:4] != b"\x1a\x45\xdf\xa3":
        return False
    length, at = _vint(head, 4)
    if length is None or head[at + length:at + length + 4] != b"\x18\x53\x80\x67":
        return False
    segment, body = _vint(head, at + length + 4)
    return segment is not None and body + segment > size


def _picture_unfinished(f) -> str | None:
    from PIL import Image

    try:
        with Image.open(f) as im:
            im.load()
    except Image.DecompressionBombError:
        return None
    except (OSError, SyntaxError, ValueError):
        return "the picture stops part way"
    return None
