"""Clean an index database that was found inside a user's folder before adopting it. It travelled
with the folder, so anyone could have written it: a row path leaving the folder would aim a later
move or delete somewhere else."""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

from mediamind.core.pathsafe import within

logger = logging.getLogger("mediamind.store")

# Every column holding a path relative to the folder.
RELATIVE_PATH_COLUMNS = (
    ("files", "path"), ("duplicate_members", "path"), ("duplicate_flags", "path"),
    ("duplicate_flags", "match_path"), ("unprocessed_files", "path"), ("manual_tags", "path"),
    ("watch_arrivals", "path"), ("no_face_kept", "path"), ("video_signatures", "path"),
    ("folder_bindings", "folder_rel"), ("binding_suggestions", "folder_rel"),
)


def scrub(db_path: Path, root: Path) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        for kind, name in conn.execute("SELECT type, name FROM sqlite_master WHERE type IN ('trigger','view')").fetchall():
            conn.execute(f'DROP {kind.upper()} IF EXISTS "{name.replace(chr(34), chr(34) * 2)}"')
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        dropped = 0
        for table, column in RELATIVE_PATH_COLUMNS:
            if table not in tables:
                continue
            bad = [(r[0],) for r in conn.execute(f"SELECT rowid, {column} FROM {table}")
                   if r[1] is None or not within(root, str(r[1]))]
            conn.executemany(f"DELETE FROM {table} WHERE rowid = ?", bad)
            dropped += len(bad)
        # Undo records hold full paths. One that leaves the folder can no longer be undone from here.
        if "manifest_entries" in tables:
            bad = {r[0] for r in conn.execute("SELECT action_id, source, destination FROM manifest_entries")
                   if any(p and not within(root, str(p)) for p in (r[1], r[2]))}
            conn.executemany("UPDATE organize_actions SET undone = 1, undo_data = NULL WHERE id = ?", [(i,) for i in bad])
            conn.executemany("DELETE FROM manifest_entries WHERE action_id = ?", [(i,) for i in bad])
        conn.commit()
        if dropped:
            logger.warning("Dropped %d rows pointing outside the folder from an adopted index", dropped)
    finally:
        conn.close()
