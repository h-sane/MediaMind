"""The switch from one index per folder to one for the app, and the way back (ADR-0013).

The folder indexes are never deleted or rewritten: they are copied aside, made read-only and
marked with `library_index/MOVED`, which every door of this and older versions reads.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import stat
import time
from contextlib import closing
from pathlib import Path

from mediamind.config import app_data_dir, library_index_db_path, people_layout_path, replace_file
from mediamind.core.libraries import LibraryRegistry
from mediamind.store import export_index
from mediamind.store.db import moved_marker
from mediamind.store.global_people import global_people_db_path
from mediamind.store.migrate_index import INDEX_NAME, migrate
from mediamind.store.migrate_shared import remap_layout
from mediamind.store.unified_views import open_index

logger = logging.getLogger("mediamind.switch")

KEEP_BACKUPS = 5


class SwitchError(RuntimeError):
    pass


def sqlite_is_safe(version: tuple[int, ...] | None = None) -> bool:
    """One shared index with two writing processes needs the WAL-reset fix."""
    v = version or sqlite3.sqlite_version_info
    return v >= (3, 51, 3) or (3, 50, 7) <= v < (3, 51, 0) or (3, 44, 6) <= v < (3, 45, 0)


def state() -> dict:
    switched = moved_marker().exists()
    to_settle = 0
    if switched:
        with closing(open_index()) as conn:
            to_settle = conn.execute("SELECT count(*) FROM migration_conflicts").fetchone()[0]
    return {"switched": switched, "sqlite": sqlite3.sqlite_version, "sqlite_ok": sqlite_is_safe(),
            "to_settle": to_settle}


def _old_databases(registry: LibraryRegistry) -> list[Path]:
    paths = [library_index_db_path(lib.root) for lib in registry.list()] + [global_people_db_path()]
    return [p for p in dict.fromkeys(paths) if p.exists()]


def _stamp() -> str:
    return f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"


def _back_up(databases: list[Path], stamp: str) -> Path:
    home = app_data_dir()
    backup = home / "backups" / f"switch-{stamp}"
    for number, source in enumerate(databases, 1):
        copy = backup / source.relative_to(home)
        copy.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(source)) as old, closing(sqlite3.connect(copy)) as new:
            old.backup(new)
        logger.info("switch: backed up %d of %d indexes", number, len(databases))
    for name in ("libraries.json", "settings.json", "people_layout.json"):
        if (home / name).exists():
            backup.mkdir(parents=True, exist_ok=True)
            shutil.copy2(home / name, backup / name)
    for old in sorted(backup.parent.glob("switch-*"), key=lambda p: p.stat().st_mtime)[:-KEEP_BACKUPS]:
        shutil.rmtree(old, ignore_errors=True)
        logger.info("switch: removed an old backup, keeping %d", KEEP_BACKUPS)
    return backup


def _writable(databases: list[Path], writable: bool) -> None:
    for path in databases:
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE if writable else stat.S_IREAD)


def _set_aside(index: Path, label: str) -> Path | None:
    """Renames an index file, its journal emptied into it first. Never deletes one."""
    if not index.exists():
        return None
    with closing(sqlite3.connect(index)) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    aside = index.with_name(f"index.{label}-{_stamp()}.sqlite3")
    index.rename(aside)
    return aside


def switch(registry: LibraryRegistry) -> dict:
    """Close every other MediaMind first: what it writes after the copy is taken is not carried."""
    if moved_marker().exists():
        raise SwitchError("MediaMind already keeps one index.")
    if not sqlite_is_safe():
        raise SwitchError(f"SQLite {sqlite3.sqlite_version} can lose data when two programs write one index. "
                          "Update it to 3.51.3 or newer first.")
    stamp = _stamp()
    index = app_data_dir() / INDEX_NAME
    _set_aside(index, "stale")  # without MOVED nothing has been using it
    databases = _old_databases(registry)
    logger.info("switch started: %d indexes", len(databases))
    backup = _back_up(databases, stamp)
    layout = people_layout_path()
    before = layout.read_bytes() if layout.exists() else None
    report = migrate(registry, apply=True)
    try:
        if before is not None:
            with closing(open_index()) as conn:
                moved = remap_layout(json.loads(before.decode("utf-8")), conn)
            tmp = layout.with_suffix(".tmp")
            tmp.write_text(json.dumps(moved, indent=2), encoding="utf-8")
            replace_file(tmp, layout)
        for path in databases:
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        _writable(databases, False)
        moved_marker().parent.mkdir(parents=True, exist_ok=True)
        moved_marker().write_text(json.dumps({"backup": str(backup)}), encoding="utf-8")
    except BaseException:
        logger.exception("switch failed after the new index was built; putting things back")
        _writable(databases, True)
        if before is not None:
            layout.write_bytes(before)
        _set_aside(index, "failed")
        raise
    logger.info("switch finished; backup in %s", backup.name)
    return report | {"backup": str(backup)}


def rollback(registry: LibraryRegistry) -> dict:
    """Back to the folder indexes as they were at the switch. What was answered since is written
    to a readable file in the backup first; the new index is renamed, not removed."""
    if not moved_marker().exists():
        raise SwitchError("There is no switch to undo.")
    backup = Path(json.loads(moved_marker().read_text(encoding="utf-8"))["backup"])
    backup.mkdir(parents=True, exist_ok=True)
    since = backup / f"answers-at-rollback-{_stamp()}.json"
    with closing(open_index()) as conn:
        export_index.write(conn, since)
    aside = _set_aside(app_data_dir() / INDEX_NAME, "rolled-back")
    _writable(_old_databases(registry), True)
    if (backup / "people_layout.json").exists():
        shutil.copy2(backup / "people_layout.json", people_layout_path())
    moved_marker().rename(moved_marker().with_name(f"MOVED.rolled-back-{_stamp()}"))
    logger.info("rollback finished")
    return {"new_index_kept_as": aside.name if aside else None, "answers_since_the_switch": str(since)}
