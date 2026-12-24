"""Files the app itself removed or moved away, told to every engine process at once.

A folder's listing is kept for a while, since a vault can take half a minute over one, and each process
keeps its own (api/pages.py answers the screen, the engine removes the files). A copy removed on
Duplicates came back on it that way: the engine paired it again from an old listing and the page
showed it from another (2026-12-25). A listing older than the moment a file left says nothing about it."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path

from mediamind.config import app_data_dir

NAME = "departed"  # in the marks folder; dropped when the engine starts
CHECK_SECONDS = 0.5

logger = logging.getLogger(__name__)
_lock = threading.Lock()
_left: dict[str, float] = {}  # path -> when it left
_file: Path | None = None  # what was read, and how far
_read = 0
_checked = 0.0


def _apply(path: str, when: float | None) -> None:
    if when is None:
        _left.pop(path, None)
    else:
        _left[path] = when


def _catch_up() -> None:
    global _file, _read, _checked
    _checked = time.monotonic()
    file = app_data_dir() / "marks" / NAME
    if file != _file:
        _file, _read = file, 0
        _left.clear()
    try:
        size = file.stat().st_size
        if size < _read:  # a new one, since the engine started again
            _read = 0
        if size == _read:
            return
        with open(file, "rb") as f:
            f.seek(_read)
            new = f.read()
    except FileNotFoundError:
        _read = 0
        return
    new = new[:new.rfind(b"\n") + 1]
    _read += len(new)
    for line in new.splitlines():
        try:
            _apply(*json.loads(line))
        except (ValueError, TypeError):
            logger.warning("departed: a line could not be read")


def _tell(*entries: tuple[str, float | None]) -> None:
    entries = [(os.path.normcase(p), when) for p, when in entries]
    with _lock:
        try:
            _catch_up()
            _file.parent.mkdir(parents=True, exist_ok=True)
            with open(_file, "ab") as f:
                f.write("".join(json.dumps(e) + "\n" for e in entries).encode())
        except OSError:  # the file operation itself is done: never fail it for this
            logger.exception("departed: other processes may show a removed file for a while")
        for e in entries:
            _apply(*e)


def note(path: str | Path) -> None:
    """This file was just removed, or found missing from a folder that is there."""
    _tell((str(path), time.time()))


def moved(source: str | Path, dest: str | Path) -> None:
    _tell((str(source), time.time()), (str(dest), None))


def when(path: str) -> float | None:
    """When the file left its place (time.time()), None when the app did not see it leave."""
    if time.monotonic() - _checked > CHECK_SECONDS:
        with _lock:
            try:
                _catch_up()
            except OSError:
                logger.warning("departed: could not be read", exc_info=True)
    return _left.get(os.path.normcase(path))
