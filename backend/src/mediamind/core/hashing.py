"""Content hashing for identity and caching.

BLAKE2b (fast, stdlib) identifies file contents. The hash keys the embedding
cache (re-scans skip unchanged files even if renamed/moved) and exact
duplicate detection.
"""

from __future__ import annotations

import hashlib
import time
from pathlib import Path
from typing import Callable

from mediamind.core.shared_open import open_shared

_CHUNK = 1 << 20  # 1 MiB


def hash_bytes(data: bytes) -> str:
    """The same hash as hash_file, for a file already read into memory."""
    return hashlib.blake2b(data, digest_size=32).hexdigest()


# Every empty file has this hash, so it says nothing about two files being the same.
EMPTY_HASH = hash_bytes(b"")


def hash_file(path: Path, pause: Callable[[], None] | None = None) -> str:
    """`pause` is called between chunks: work nobody waits for gives way there."""
    h = hashlib.blake2b(digest_size=32)
    with open_shared(path) as fh:
        while chunk := fh.read(_CHUNK):
            h.update(chunk)
            if pause is not None:
                pause()
    return h.hexdigest()


# Fingerprinting a multi-GB video byte by byte means downloading all of it from a
# slow or remote drive before a single frame is looked at (the 90 s cap then fails
# it). A sampled fingerprint reads a few slices instead. It identifies a video for
# the face cache; it is NOT proof two files are identical (see SAMPLED_PREFIX).
SAMPLED_MIN_BYTES = 64 * 1024 * 1024
SAMPLED_PREFIX = "s1:"
_SLICE = 1 << 20
_SLICE_POSITIONS = (0.0, 0.25, 0.5, 0.75)


def sampled_hash(path: Path, size: int) -> str:
    """BLAKE2b over the file size plus five 1 MiB slices (start, quarter points,
    end). Prefixed so nothing mistakes it for a whole-file hash."""
    h = hashlib.blake2b(digest_size=32)
    h.update(size.to_bytes(8, "little"))
    offsets = [int(size * f) for f in _SLICE_POSITIONS] + [max(0, size - _SLICE)]
    with open_shared(path) as fh:
        for off in offsets:
            fh.seek(off)
            h.update(fh.read(_SLICE))
    return SAMPLED_PREFIX + h.hexdigest()


def is_sampled(content_hash: str | None) -> bool:
    return bool(content_hash) and content_hash.startswith(SAMPLED_PREFIX)


def identity_hash(path: Path, size: int, video: bool, whole_exists: Callable[[], bool],
                  pause: Callable[[], None] | None = None) -> str:
    """The hash a new file is recorded under. A large video is sampled: reading it through takes
    minutes on a slow drive. Not when a file of its size was recorded in full somewhere
    (`whole_exists`): only the same kind of hash recognises it, with its names and its copies."""
    if video and size >= SAMPLED_MIN_BYTES and not whole_exists():
        return sampled_hash(path, size)
    return hash_file(path, pause)


_PROBE = 64 * 1024


def same_slices(a: Path, b: Path, size: int) -> bool:
    """Whether two files of `size` bytes agree at the start, middle and end, read from both now; a
    small file is read whole. Three short reads where a whole video is a minute on a slow vault."""
    spans = [(0, size)] if whole_in_slices(size) else [(at, _PROBE) for at in (0, (size - _PROBE) // 2, size - _PROBE)]
    with open_shared(a) as first, open_shared(b) as second:
        for at, n in spans:
            first.seek(at)
            second.seek(at)
            if first.read(n) != second.read(n):
                return False
    return True


def whole_in_slices(size: int) -> bool:
    """Whether same_slices reads every byte of a file this large."""
    return size <= 4 * _PROBE


def same_bytes(a: Path, b: Path, deadline: float | None = None) -> bool:
    """Both files read through and compared, stopping at the first difference. Equal sampled
    hashes are not proof of that. TimeoutError past `deadline`
    (time.monotonic): a request must not go on to delete after the app has given up on it."""
    with open_shared(a) as first, open_shared(b) as second:
        while True:
            if deadline is not None and time.monotonic() > deadline:
                raise TimeoutError
            chunk = first.read(_CHUNK)
            if chunk != second.read(_CHUNK):
                return False
            if not chunk:
                return True
