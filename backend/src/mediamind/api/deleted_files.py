"""What follows a delete the user made: the files leave the index and every page at once.

One request does all of it. The app used to ask each registered folder in turn, and the page waited
for all of them (8 to 12 s a picture, 2026-12-28)."""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path

from mediamind.api.routes import notices, suggestions
from mediamind.core import departed, placement, whos_who_cache
from mediamind.core.reachability import same_drive_name
from mediamind.store.db import open_library_db
from mediamind.store.missing_files import forget_missing

logger = logging.getLogger(__name__)


def _spelled(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(path)).rstrip(os.sep) + os.sep


def forget(app, paths: list[str], sure: bool = False) -> int:
    """Drop the index rows of those of `paths` that are gone from disk, in every registered folder
    that holds them; returns how many. `sure`: just deleted, so the drive is not asked again.
    Never touches a file."""
    start = time.perf_counter()
    paths = [str(same_drive_name(Path(p))) for p in paths]
    gone = paths if sure else [p for p in paths if not os.path.lexists(p)]
    if not sure:
        for path in gone:
            departed.note(path)
    wanted = [_spelled(p) for p in gone]
    refresher = getattr(app.state, "example_refresher", None)
    removed = 0
    for library in app.state.registry.list():
        top = _spelled(library.path)
        # A deleted folder can hold registered ones as well as lie in one.
        if not any(p.startswith(top) or top.startswith(p) for p in wanted):
            continue
        try:
            conn = open_library_db(Path(library.path))
            try:
                removed += forget_missing(conn, Path(library.path), gone, sure=sure)
            finally:
                conn.close()
        # The files are gone either way, and the next read of the folder drops them.
        except Exception:
            logger.exception("a deleted file is still in the index of one folder")
        suggestions.forget(library.id)
        placement.forget_named_files(library.id)
        notices.forget(library.id)
        if refresher is not None:
            refresher.mark(library.id)
    if removed:
        whos_who_cache.forget()
    logger.info("%d deleted file(s) taken out of the index in %.0f ms (%d record(s))",
                len(gone), (time.perf_counter() - start) * 1000, removed)
    return removed
