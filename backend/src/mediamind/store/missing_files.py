"""Forget index rows of files that are gone from disk (deleted in review, in Explorer, anywhere).

Only the index changes: a files row goes, and its faces and open review questions go with it
by cascade. Names are keyed by content hash (face_assignments), so a file that comes back
keeps them. Nothing on disk is touched.

One directory listing per indexed folder, not one stat per file: on a network vault that is
2 s instead of 37 s for a 1,000-file library, and none for a folder whose date has not moved
(20 s a folder on a busy vault, at every read of Suggestions). A folder that can't be listed (drive offline,
unmounted, no permission) is skipped, so an unreachable library never loses its index.
"""

from __future__ import annotations

import os
import sqlite3
from collections import defaultdict
from pathlib import Path

from mediamind.store import file_lookup, scoped
from mediamind.store.db import when_free


arriving = lambda: []  # noqa: E731  (set by the app: files on their way in; None when that is not known yet)


# Files that are not where the index has them and whose record waits to be taken over, per folder:
# no list shows or counts them meanwhile. By path as well, since a record that moved is there again.
waiting: dict[str, set[tuple[int, str]]] = {}


def _perhaps_moved(conn: sqlite3.Connection, gone: list[int]) -> set[int]:
    """Which of the missing may be a file now arriving elsewhere (core/moved_outside.py): it takes
    their record over, so it is not forgotten before that. Size alone decides; a later read drops
    what turns out to be deleted."""
    paths = arriving()
    if paths is None or len(paths) > 300:  # a stat each, on what may be a slow drive
        return set(gone)
    sizes = set()
    for p in paths:
        try:
            sizes.add(os.stat(p).st_size)
        except OSError:
            pass
    return {fid for fid in gone if sizes and conn.execute("SELECT size FROM files WHERE id = ?", (fid,)).fetchone()[0] in sizes}


def _inside(root: Path, paths: list[str]) -> list[str]:
    """Those of the absolute `paths` that lie under `root`, as the index names them."""
    top = os.path.normpath(root).rstrip(os.sep) + os.sep
    return [p[len(top):].replace(os.sep, "/") for p in map(os.path.normpath, paths)
            if os.path.normcase(p).startswith(os.path.normcase(top))]


def forget_missing(conn: sqlite3.Connection, root: Path, only: list[str] | None = None,
                   sure: bool = False) -> int:
    """Delete files rows whose file no longer exists under `root`; returns how many
    are newly gone, those still waiting to be found elsewhere included. `only`: absolute
    paths, the files an action just deleted or moved, so no folder is listed for them. `sure`: it
    deleted them itself, so their drive is not even asked whether they are gone."""
    if only is not None:
        from mediamind.core.copies import forget_listings

        forget_listings(only)
        # Asked for by path: reading a folder's every row to find one file took seconds a delete.
        gone = [r["id"] for r in file_lookup.file_rows_for(conn, _inside(root, only), "id, path")
                if sure or not os.path.lexists(os.path.join(root, r["path"]))]
        return when_free(conn, lambda: _forget(conn, gone)) if gone and (sure or root.is_dir()) else 0

    from mediamind.core import copies

    if copies.stand_aside():
        return 0  # the next read, once the job has ended, drops them

    by_folder: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for r in conn.execute("SELECT id, path FROM files"):
        parent, _, name = r["path"].replace("\\", "/").rpartition("/")
        by_folder[parent or "."].append((r["id"], name.casefold()))

    gone: list[int] = []
    held: set[int] = set()
    for folder, files in by_folder.items():
        present = copies.names_in(str(root / folder))  # lists a folder again only once its date moved
        # None: it can't be read. Empty: the whole folder is gone, if the library is still there.
        if present is None or (not present and not root.is_dir()):
            continue
        gone += [fid for fid, name in files if name not in present]

    if gone:
        held = _perhaps_moved(conn, gone)
        gone = [fid for fid in gone if fid not in held]
    before = waiting.get(str(root), set())
    now = {(fid, conn.execute("SELECT path FROM files WHERE id = ?", (fid,)).fetchone()[0]) for fid in held}
    waiting[str(root)] = now
    return (_forget(conn, gone) if gone else 0) + len(now - before)


def _forget(conn: sqlite3.Connection, gone: list[int]) -> int:
    if gone:
        # Answers kept by path go too, so a person's pictures never list a file that isn't there.
        key = "volume_id, path_key" if scoped.folder_of(conn) else "path"
        for table in ("manual_tags", "no_face_kept"):
            conn.executemany(f"DELETE FROM main.{table} WHERE ({key}) = (SELECT {key} FROM main.files WHERE id = ?)",
                             [(fid,) for fid in gone])
        conn.executemany("DELETE FROM main.files WHERE id = ?", [(fid,) for fid in gone])
        conn.commit()
    return len(gone)
