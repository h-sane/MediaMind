"""Files MediaMind itself just put somewhere, so a watched folder does not take them for new ones.

A move changes where a file is and nothing else: its faces, names and fingerprints are in the
index already and follow it there (core/reindex.py). The watcher still sees a file appear, and
would read it, look for faces and check it for copies all over again.
"""

from __future__ import annotations

import os
import threading

from mediamind.core.file_claims import file_key

_lock = threading.Lock()
_ours: dict[str, tuple[int, int] | None] = {}  # file -> its size and date when the watcher first reported it


def expect(path: str | os.PathLike) -> None:
    """A file is about to be put at `path`, and its record follows it."""
    with _lock:
        _ours[file_key(path)] = None


def forget(paths) -> None:
    """Nothing was put at these after all, or the index could not follow: whatever appears there is new."""
    with _lock:
        for p in paths:
            _ours.pop(file_key(p), None)


def news(paths: list[str]) -> list[str]:
    """`paths` without the files MediaMind put there and nobody changed since."""
    out = []
    for p in paths:
        key = file_key(p)
        with _lock:
            if key not in _ours:
                out.append(p)
                continue
        try:
            st = os.stat(p)
        except OSError:
            continue  # moved on already
        now = (st.st_size, st.st_mtime_ns)
        with _lock:
            if _ours.get(key) is None:
                _ours[key] = now
            elif _ours[key] != now:
                del _ours[key]
                out.append(p)
    return out
