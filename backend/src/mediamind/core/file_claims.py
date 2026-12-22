"""Who is working on which files right now.

A delete and a move may work in the same folder at the same time; only the files themselves must
not be touched by two at once. Each takes the files of its next step, all or none, and gives them
back when that step is done. A second one that needs any of them waits for that step, never for
the whole job.
"""

from __future__ import annotations

import os
import threading
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Iterator

from mediamind.core.reachability import same_drive_name

_held: set[str] = set()
_changed = threading.Condition()


@lru_cache(maxsize=4096)
def _folder(folder: str) -> str:
    return str(same_drive_name(Path(folder)))


def file_key(path: Path | str) -> str:
    """One name per file, whether reached by a drive letter or its network name."""
    folder, name = os.path.split(str(path))
    return os.path.normcase(os.path.join(_folder(folder), name))


@contextmanager
def claim(paths: Iterable[Path | str]) -> Iterator[None]:
    """Hold these files for the length of the block. Never nested: a thread holding files asks for no more."""
    keys = {file_key(p) for p in paths}
    with _changed:
        while keys & _held:
            _changed.wait()
        _held.update(keys)
    try:
        yield
    finally:
        with _changed:
            _held.difference_update(keys)
            _changed.notify_all()
