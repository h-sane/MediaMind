"""What one engine process tells the others: "the user changed something", "new files were taken in".

The engine works in the background and a second process answers what is on screen (api/pages.py);
the command line is a third. Each keeps answers in its own memory, so "drop what you kept" has to
reach all of them: a mark is an empty file whose time says when it last happened."""

from __future__ import annotations

import logging
from pathlib import Path

from mediamind.config import app_data_dir

WRITTEN = "written"  # the user, a job they started or a command: what was kept may be wrong
ARRIVED = "arrived"  # the watcher took files in: what was kept is only behind
MOVING = "moving"  # there while a job moves or removes the user's files
NOTICES = "notices-"  # + a folder's id: Suggestions has to read that folder again

logger = logging.getLogger(__name__)


def _file(name: str) -> Path:
    return app_data_dir() / "marks" / name


def bump(name: str) -> None:
    path = _file(name)
    try:
        before = at(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
        if at(name) == before:  # two within one tick of the file clock
            import os

            os.utime(path, ns=(before + 100, before + 100))
    except OSError:
        logger.exception("The mark %s could not be made: another process may show an old answer", name)


def drop(name: str) -> None:
    try:
        _file(name).unlink(missing_ok=True)
    except OSError:
        logger.exception("The mark %s could not be removed", name)


def names(start: str) -> list[str]:
    try:
        return [p.name for p in _file("x").parent.iterdir() if p.name.startswith(start)]
    except OSError:
        return []


def at(name: str) -> int:
    try:
        return _file(name).stat().st_mtime_ns
    except OSError:
        return 0
