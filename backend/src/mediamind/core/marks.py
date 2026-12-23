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


def at(name: str) -> int:
    try:
        return _file(name).stat().st_mtime_ns
    except OSError:
        return 0
