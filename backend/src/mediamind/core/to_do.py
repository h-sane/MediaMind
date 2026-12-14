"""Suggestions' to-do list: per watched folder, what is still left to do there (s138).

Suggestions is the user's notice board. Besides its own rows it lists, for every folder that
still has work in it, a line like "PRISM: 12 files to move, 3 to check" with a button that opens
that folder's Who's who (or Duplicates) in a new tab, where every control already is. A line
stays while anything is left and goes away by itself once the work there is done: it is worked
out again from the index, never stored, so there is nothing to clear.

  to_move   files Move takes from that folder (placement reasons starting "ready")
  to_check  files waiting for the user's answer first ("check", "groups_waiting", and "confirm":
            a guest's file to confirm before it leaves the folder)
  duplicates  sets in the folder's last duplicate check that still hold two or more files
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from mediamind.core import placement

TO_CHECK = ("check", "groups_waiting", "confirm")


def _to_move(part: dict) -> int:
    # Any "ready…" reason: a reason added later for files Move takes (guests, say) counts too.
    return sum(n for k, n in part.items() if k.startswith("ready"))


def folder_entries(gp_conn: sqlite3.Connection, conn: sqlite3.Connection, library_id: str, root: Path,
                   *, inbox: bool = False) -> list[dict]:
    """One entry per folder of this library with files to move or check, most work first."""
    out = []
    for under, part in placement.loose_by_folder(gp_conn, conn, library_id, root, inbox=inbox).items():
        to_move, to_check = _to_move(part), sum(part.get(k, 0) for k in TO_CHECK)
        if to_move or to_check:
            out.append({"under": under, "to_move": to_move, "to_check": to_check})
    out.sort(key=lambda e: (-(e["to_move"] + e["to_check"]), e["under"].casefold()))
    return out


def duplicate_sets(conn: sqlite3.Connection) -> int:
    """Sets in the folder's last duplicate check still waiting: two or more files not yet sent to
    the Recycle Bin, not set aside (the Duplicates page shows exactly these)."""
    scan = conn.execute(
        "SELECT id FROM scans WHERE type = 'dedupe' ORDER BY started_at DESC LIMIT 1").fetchone()
    if scan is None:
        return 0
    row = conn.execute(
        """SELECT COUNT(*) FROM duplicate_groups g
           WHERE g.scan_id = ? AND g.ignored_at IS NULL
             AND (SELECT COUNT(*) FROM duplicate_members m
                  WHERE m.group_id = g.id AND (m.resolution IS NULL OR m.resolution != 'trashed')
                    AND NOT EXISTS (SELECT 1 FROM ignored_files ig WHERE ig.content_hash = m.content_hash)) >= 2""",
        (scan["id"],)).fetchone()
    return int(row[0]) if row else 0
