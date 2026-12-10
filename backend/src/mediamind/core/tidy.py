"""Remove the `.mediamind` folders older versions left inside the user's folders.

Nothing MediaMind runs on lives there any more (ADR-0004): the index, thumbnails and move
records are in app data. What is left is move records from before that change, which undo still
finds by the full path stored with each action, and regenerable thumbnails. The records are
copied into app data and their stored paths rewritten before the old copy goes; a folder holding
anything else is left alone and reported.
"""

from __future__ import annotations

import logging
import os
import shutil
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from mediamind.config import LIBRARY_DATA_DIRNAME, library_data_dir
from mediamind.core.libraries import Library, LibraryRegistry
from mediamind.store import global_people as gp_store
from mediamind.store import route_writes
from mediamind.store.db import open_library_db

logger = logging.getLogger("mediamind.tidy")

# (database, table) pairs that remember a manifest by its full path
_LIBRARY_TABLE = "organize_actions"
_GLOBAL_TABLE = "global_move_actions"


@dataclass
class Tidy:
    folders: int = 0
    manifests: int = 0
    thumbs: int = 0
    removed: int = 0
    unreachable: list[str] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _key(p: str | Path) -> str:
    return os.path.normcase(os.path.normpath(str(p)))


def _scan(data: Path) -> tuple[list[Path], list[Path], list[Path], list[Path]] | None:
    """(manifest files, thumbs folders, nested data folders, all folders) or None when the
    folder holds anything that is not a record or a cache."""
    manifests: list[Path] = []
    thumbs: list[Path] = []
    nested: list[Path] = []
    folders: list[Path] = [data]
    for entry in os.scandir(data):
        p = Path(entry.path)
        if entry.is_dir(follow_symlinks=False) and entry.name == "manifests":
            if any(not (e.is_file(follow_symlinks=False) and e.name.lower().endswith(".csv"))
                   for e in os.scandir(p)):
                return None
            manifests += [Path(e.path) for e in os.scandir(p)]
            folders.append(p)
        elif entry.is_dir(follow_symlinks=False) and entry.name == "thumbs":
            if any(not (f.suffix.lower() == ".jpg" and f.is_file()) for f in p.rglob("*") if not f.is_dir()):
                return None
            thumbs.append(p)
        elif entry.is_dir(follow_symlinks=False) and entry.name == LIBRARY_DATA_DIRNAME:
            inner = _scan(p)
            if inner is None:
                return None
            manifests += inner[0]
            thumbs += inner[1]
            nested += [p, *inner[2]]
            folders += inner[3]
        else:
            return None
    return manifests, thumbs, nested, folders


def _repoint(conn: sqlite3.Connection, table: str, moved: dict[str, str], setter) -> int:
    n = 0
    key = "id" if table == _LIBRARY_TABLE else "rowid"  # a folder view has no rowid
    for row in conn.execute(f"SELECT {key}, manifest_path FROM {table} WHERE manifest_path IS NOT NULL").fetchall():
        new = moved.get(_key(row[1]))
        if new:
            setter(conn, row[0], new)
            n += 1
    return n


def _free_name(dest_dir: Path, name: str) -> Path:
    dest = dest_dir / name
    i = 1
    while dest.exists():
        dest = dest_dir / f"{dest.stem}-old{i}{dest.suffix}"
        i += 1
    return dest


def tidy_folder(lib: Library, apply: bool, out: Tidy) -> None:
    data = lib.root / LIBRARY_DATA_DIRNAME
    if not data.is_dir():
        return
    found = _scan(data)
    out.folders += 1
    if found is None:
        out.blocked.append(lib.name)
        logger.warning("tidy: %s has something besides records and thumbnails in %s; left alone",
                       lib.name, LIBRARY_DATA_DIRNAME)
        return
    manifests, thumbs, nested, folders = found
    out.manifests += len(manifests)
    out.thumbs += sum(1 for t in thumbs for f in t.rglob("*.jpg"))
    if not apply:
        return
    dest_dir = library_data_dir(lib.root) / "manifests"
    dest_dir.mkdir(parents=True, exist_ok=True)
    moved: dict[str, str] = {}
    for src in manifests:
        dest = _free_name(dest_dir, src.name)
        shutil.copy2(src, dest)
        if dest.stat().st_size != src.stat().st_size:
            dest.unlink()
            raise OSError(f"copy of {src.name} came out a different size")
        moved[_key(src)] = str(dest)
    if moved:
        conn = open_library_db(lib.root)
        gp = gp_store.open_global_db()
        try:
            _repoint(conn, _LIBRARY_TABLE, moved, route_writes.set_organize_manifest)
            conn.commit()  # before the other writes: both may be the one app-wide index
            _repoint(gp, _GLOBAL_TABLE, moved, route_writes.set_global_move_manifest)
            gp.commit()
        finally:
            conn.close()
            gp.close()
    for src in manifests:
        src.unlink()
    for t in thumbs:
        shutil.rmtree(t)
    for d in sorted([*folders, *nested], key=lambda p: len(p.parts), reverse=True):
        if d.is_dir():
            try:
                d.rmdir()
            except OSError:
                pass  # still holds the nested folder's own leftovers; the next run takes it
    if not data.exists():
        out.removed += 1


def tidy(registry: LibraryRegistry, apply: bool) -> Tidy:
    out = Tidy()
    for lib in registry.list():
        if not lib.root.is_dir():
            out.unreachable.append(lib.name)
            continue
        try:
            tidy_folder(lib, apply, out)
        except Exception:
            logger.exception("tidy: %s failed; nothing of its was removed", lib.name)
            out.errors.append(lib.name)
    logger.info("tidy (%s): %d folders had %s, %d records, %d thumbnails, %d removed, %d unreachable, "
                "%d left alone, %d failed", "applied" if apply else "dry run", out.folders, LIBRARY_DATA_DIRNAME,
                out.manifests, out.thumbs, out.removed, len(out.unreachable), len(out.blocked), len(out.errors))
    return out
