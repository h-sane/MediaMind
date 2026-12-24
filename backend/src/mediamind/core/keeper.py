"""Which copy of a set is suggested to stay. One rule for a folder's own sets and for copies across
folders (the maintainer, 2026-12-20): a copy that is clearly better stays, wherever it is: the longer
video, the larger picture, the one much less compressed. Between copies that are as good as each
other, the one already sorted into its folder stays and the one that just arrived goes. Another file
size at the same length and pixels is mostly another encoding, so it counts only when it is far
apart (the maintainer, 2026-12-25), or between copies in equally settled places."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

from mediamind.core.video_signature import durations_close

# A copy with at least this share of the best one's pixels is as good as it.
AS_GOOD = 0.9
# One with less than this share of the biggest one's bytes was compressed much harder.
MUCH_SMALLER = 0.5

# Folder names that signal "not yet organized": a named folder (a person's or group's name)
# reflects a deliberate choice and a generic one doesn't.
_GENERIC_FOLDER_NAMES = {"unknown", "unnamed", "untitled", "new folder"}
_GENERIC_FOLDER_PREFIXES = ("test", "temp")


def is_generic_folder(name: str) -> bool:
    n = name.strip().lower()
    return not n or n in _GENERIC_FOLDER_NAMES or n.startswith(_GENERIC_FOLDER_PREFIXES)


@dataclass(frozen=True)
class Candidate:
    path: str
    pixels: int  # 0: not known
    size: int
    mtime: float
    duration: float = 0.0  # seconds, 0: not a video or not known


def choose(files: Sequence[Candidate], rank: Callable[[str], int] = lambda path: 0) -> int:
    """The index of the copy to keep. `rank(path)`: how settled the place is, higher stays."""
    pool = list(range(len(files)))
    longest = max(f.duration for f in files)
    pool = [i for i in pool if not files[i].duration or durations_close(files[i].duration, longest)]
    pixels = max(files[i].pixels for i in pool)
    pool = [i for i in pool if not files[i].pixels or files[i].pixels >= AS_GOOD * pixels]
    size = max(files[i].size for i in pool)
    pool = [i for i in pool if files[i].size >= MUCH_SMALLER * size]

    def key(i: int) -> tuple:
        f = files[i]
        return rank(f.path), not is_generic_folder(Path(f.path).parent.name), f.pixels, f.size, -f.mtime

    return max(pool, key=key)
