"""Taking a file that is still downloading out of the index (core/downloading.py)."""

from __future__ import annotations

import os
import sqlite3

from mediamind.store import scoped


def forget(conn: sqlite3.Connection, paths: list[str]) -> list[str]:
    """Drop these files (library-relative) and everything read from them. The user's own labels
    are filed by path and stay, for when the file is whole. Returns those the index knew."""
    where, args = scoped.here(conn)
    known = []
    for path in paths:
        rows = conn.execute("DELETE FROM main.files WHERE id IN (SELECT id FROM files WHERE path = ?)", (path,)).rowcount
        rows += conn.execute("DELETE FROM main.duplicate_members WHERE id IN (SELECT id FROM duplicate_members"
                             " WHERE path = ? AND resolution IS NOT 'trashed')", (path,)).rowcount
        for table in ("unprocessed_files", "video_signatures"):
            rows += conn.execute(f"DELETE FROM main.{table} WHERE path = ?{where}", (path, *args)).rowcount
        if rows:
            known.append(path)
    conn.commit()
    return known


def forget_shared(gp: sqlite3.Connection, paths: list[str]) -> int:
    """Their fingerprints, and the open copy pairs with one of them (absolute paths). Pairs the user
    answered stay answered. Returns how many pairs went."""
    wanted = {os.path.normcase(p) for p in paths}
    gp.executemany("DELETE FROM main.fingerprints WHERE path = ?", [(p,) for p in paths])
    pairs = [(r["id"],) for r in gp.execute("SELECT id, path, other_path FROM arrival_copies WHERE resolved IS NULL").fetchall()
             if os.path.normcase(r["path"]) in wanted or os.path.normcase(r["other_path"]) in wanted]
    gp.executemany("DELETE FROM main.arrival_copies WHERE id = ?", pairs)
    gp.commit()
    return len(pairs)
