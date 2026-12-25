"""Who's who's answers on disk, so the first screen after a start is ready at once.

`PRAGMA data_version` means nothing after a restart, so no stamp can say a kept answer is still
right. Instead an answer from the last run is shown once, marked (KEPT_HEADER) so that the page asks
again at once, and the second ask is always worked out afresh (core/whos_who_cache.py).

Every answer carries the id in `generation`. A write by the user, a job they started or a
`mediamind` command removes that one file, which makes them all void in one step: a question already
answered never comes back after a restart, not even when an answer was being saved at that moment.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sys
import threading
import uuid
from functools import lru_cache
from pathlib import Path
from typing import Callable

from mediamind.config import app_data_dir, replace_file
from mediamind.core import marks

logger = logging.getLogger(__name__)

KEPT_HEADER = "X-MediaMind-Kept"
_lock = threading.Lock()  # picking or removing the generation
_seen: set[tuple[str, tuple]] = set()  # (data folder, key) shown from disk or worked out by this process


def _folder() -> Path:
    return app_data_dir() / "kept_answers"


def _file(key: tuple) -> Path:
    return _folder() / (hashlib.sha256(repr(key).encode()).hexdigest()[:32] + ".answer")


@lru_cache(maxsize=1)
def code_version() -> int:
    """Changes with the engine's code: an answer of another version may have another shape."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).stat().st_mtime_ns
    return max(p.stat().st_mtime_ns for p in Path(__file__).parents[1].rglob("*.py"))


def _generation() -> str | None:
    try:
        return (_folder() / "generation").read_text("ascii")
    except OSError:
        return None


def drop() -> None:
    """What is on disk is no longer to be shown, nor what another process of the engine keeps."""
    marks.bump(marks.WRITTEN)
    try:
        with _lock:
            (_folder() / "generation").unlink(missing_ok=True)
    except OSError:
        logger.exception("Kept answers could not be dropped")


def load(key: tuple, folders: int) -> tuple[bytes, str] | None:
    """The last run's answer (body, media type), at most once per key. `folders`: the folder
    list's file time; an answer from before it changed is not shown."""
    seen = (str(app_data_dir()), key)
    with _lock:
        if seen in _seen:
            return None
        _seen.add(seen)
        generation = _generation()
    if generation is None:
        return None
    try:
        head, _, body = _file(key).read_bytes().partition(b"\n")
        about = json.loads(head)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        logger.warning("A kept answer could not be read", exc_info=True)
        return None
    if about != {"generation": generation, "code": code_version(), "folders": folders, "size": len(body), "type": about.get("type")}:
        return None
    return body, about["type"]


def save(key: tuple, folders: int, body: bytes, media_type: str, current: Callable[[], bool]) -> None:
    """Keeps an answer for the next start, unless something was written since it was read (`current`)."""
    aside = None
    try:
        folder = _folder()
        with _lock:
            _seen.add((str(app_data_dir()), key))
            if not current():
                return
            generation = _generation()
            if generation is None:
                folder.mkdir(parents=True, exist_ok=True)
                for old in folder.glob("*.answer*"):
                    old.unlink(missing_ok=True)
                generation = uuid.uuid4().hex
                (folder / "generation").write_text(generation, "ascii")
        head = {"generation": generation, "code": code_version(), "folders": folders, "size": len(body), "type": media_type}
        aside = _file(key).with_suffix(f".answer-{uuid.uuid4().hex}")
        aside.write_bytes(json.dumps(head).encode() + b"\n" + body)
        replace_file(aside, _file(key))
    except OSError:  # a full disk, a virus scanner: the next start works it out as before
        logger.warning("An answer could not be kept for the next start", exc_info=True)
        if aside is not None:
            try:
                aside.unlink(missing_ok=True)
            except OSError:
                pass
