"""Every video fingerprint of every folder, for matching a video with videos in other folders.

In the one index this is one table. With an index per folder (tests, before the switch) each
folder's own table is read in turn, as the shared fingerprints are filled."""

from __future__ import annotations

import logging
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from mediamind.core import folder_choices, video_signature
from mediamind.store.db import LibraryOffline, library_index_exists, open_library_db, reads_unified
from mediamind.store.unified_views import open_index

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class VideoPrint:
    path: str  # absolute
    library_id: str
    root: str  # that folder; the fingerprint is kept in its index under rel
    rel: str
    size: int
    mtime: float
    signature: video_signature.VideoSignature
    key: str  # the path normcased, to look it up by
    tails: str | None = None  # frames read of it already (store.duplicates.cached_tails)


@lru_cache(maxsize=200_000)
def _print(root: str, library_id: str, rel: str, size: int, mtime: float, text: str, tails: str | None) -> VideoPrint | None:
    """One row read: kept, since the whole table is asked for again after every write to the index."""
    if video_signature.slow_since(text) is not None:
        return None
    try:
        sig = video_signature.decode(text)
    except (ValueError, IndexError):
        return None
    if sig is None:
        return None
    path = str(Path(root) / rel)
    return VideoPrint(path, library_id, root, rel, size, mtime, sig, os.path.normcase(path), tails)


def load(libraries) -> list[VideoPrint]:
    """One entry a file: where nested folders each have one, the newest."""
    roots = {lib.id: str(lib.root) for lib in libraries}
    rows: list[tuple] = []
    columns = "path, size, mtime, signature, tails"
    if reads_unified():
        with closing(open_index()) as conn:
            rows = [(r["folder_id"], *tuple(r)[1:]) for r in conn.execute(f"SELECT folder_id, {columns} FROM video_signatures")]
    else:
        for lib in libraries:
            if not library_index_exists(lib.root):
                continue
            try:
                with closing(open_library_db(lib.root)) as conn:
                    rows += [(lib.id, *r) for r in conn.execute(f"SELECT {columns} FROM video_signatures")]
            except (LibraryOffline, OSError, sqlite3.Error):
                logger.info("video fingerprints of one folder left out: its index can't be opened")
    out: dict[str, VideoPrint] = {}
    ignored = folder_choices.ignored_test()
    for library_id, *row in rows:
        root = roots.get(library_id)
        p = _print(root, library_id, *row) if root is not None else None
        if p is not None and (p.key not in out or out[p.key].mtime < p.mtime) and not ignored(p.path):
            out[p.key] = p
    return list(out.values())


def videos_without(conn: sqlite3.Connection) -> list[tuple[str, int, float]]:
    """(path, size, date) of this folder's indexed videos that have no fingerprint of their present
    version. One that timed out lately counts as having one."""
    from mediamind.store.duplicates import cached_video_signature

    rows = conn.execute("SELECT path, size, mtime FROM files WHERE kind = 'video' AND size > 0").fetchall()
    return [(r["path"], r["size"], r["mtime"]) for r in rows
            if cached_video_signature(conn, r["path"], r["size"], r["mtime"]) is None]
