"""Persistence helpers for duplicate scan results and user resolutions."""

from __future__ import annotations

import json
from mediamind.store import scoped
from mediamind.store.file_lookup import SAME_DATE_S
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


@dataclass
class StoredMember:
    id: int
    path: str  # relative to library root, forward-slash separated
    size: int
    mtime: float
    kind: str
    width: int
    height: int
    suggested_keep: bool
    resolution: str | None  # None | "keep" | "trash" | "trashed"
    content_hash: str  # stable cross-scan identity, see core.dedupe.DuplicateFile.identity


@dataclass
class StoredGroup:
    id: int
    match: str  # "exact" | "near"
    files: list[StoredMember]


@dataclass
class StoredScan:
    id: str
    scanned_at: float | None
    summary: dict
    groups: list[StoredGroup]


def persist_scan(
    conn: sqlite3.Connection,
    scan_id: str,
    groups: list,  # list[DuplicateGroup] — avoid circular import
    library_root: Path,
    started_at: float,
    finished_at: float,
    params: dict,
    summary: dict,
) -> None:
    """Replace previous dedupe results with this scan (single-active-result model).

    Cascade delete removes old groups and members via the FK relationship.
    """
    old_ids = [
        r["id"]
        for r in conn.execute("SELECT id FROM scans WHERE type = 'dedupe'").fetchall()
    ]
    for old_id in old_ids:
        # Explicit delete; FK cascade handles members via group FK.
        conn.execute("DELETE FROM main.duplicate_groups WHERE scan_id = ?", (old_id,))
    if old_ids:
        placeholders = ",".join("?" * len(old_ids))
        conn.execute(f"DELETE FROM main.scans WHERE id IN ({placeholders})", old_ids)

    scoped.insert(conn, "scans", {
        "id": scan_id, "type": "dedupe", "state": "succeeded", "params": json.dumps(params),
        "started_at": started_at, "finished_at": finished_at, "summary": json.dumps(summary)})

    for group in groups:
        cursor = scoped.insert(conn, "duplicate_groups", {"scan_id": scan_id, "match": group.match})
        group_id = cursor.lastrowid
        for f in group.files:
            rel = Path(f.path).relative_to(library_root)
            rel_str = rel.as_posix()  # always forward-slash for cross-platform consistency
            scoped.insert(conn, "duplicate_members", {
                "group_id": group_id, "path": rel_str, "size": f.size, "mtime": f.mtime, "kind": f.kind,
                "width": f.width, "height": f.height, "suggested_keep": int(f.is_best), "content_hash": f.identity})

    conn.commit()


def cached_video_signature(conn: sqlite3.Connection, rel: str, size: int, mtime: float,
                           column: str = "signature") -> str | None:
    """The stored fingerprint text, only if the file is unchanged since it was taken."""
    if getattr(conn, "volume_id", None) is None:
        row = conn.execute(f"SELECT {column} AS found FROM video_signatures WHERE path = ? AND size = ? AND ABS(mtime - ?) <= ?",
                           (rel, size, mtime, SAME_DATE_S)).fetchone()
    else:
        # The app-wide index: a fingerprint belongs to the file, whichever folder's scan took it.
        full = f"{conn.folder_path}/{rel}" if conn.folder_path else rel
        row = conn.execute(
            f"SELECT s.{column} AS found FROM main.folders fo JOIN main.video_signatures s ON s.folder_id = fo.id "
            "AND s.path = substr(?1, CASE WHEN fo.path = '' THEN 1 ELSE length(fo.path) + 2 END) "
            "WHERE fo.volume_id = ?2 AND (fo.path = '' OR substr(?1, 1, length(fo.path) + 1) = fo.path || '/') "
            "AND s.size = ?3 AND ABS(s.mtime - ?4) <= ?5", (full, conn.volume_id, size, mtime, SAME_DATE_S)).fetchone()
    return None if row is None else row["found"]


def cached_tails(conn: sqlite3.Connection, rel: str, size: int, mtime: float) -> dict:
    """Frames of this video already read to compare it with shorter ones: {"seconds": hash}."""
    text = cached_video_signature(conn, rel, size, mtime, column="tails")
    return json.loads(text) if text else {}


def store_tails(conn: sqlite3.Connection, rel: str, size: int, mtime: float, signature: str, tails: dict) -> None:
    store_video_signatures(conn, [(rel, size, mtime, signature)], tails=json.dumps(tails))


def store_video_signatures(conn: sqlite3.Connection, rows: list[tuple[str, int, float, str]],
                           tails: str | None = None) -> None:
    """rows: (library-relative path, size, mtime, fingerprint text)."""
    for rel, size, mtime, signature in rows:
        scoped.insert(conn, "video_signatures",
                      {"path": rel, "size": size, "mtime": mtime, "signature": signature, "tails": tails},
                      tail=f"ON CONFLICT({scoped.conflict(conn, 'path')}) DO UPDATE SET size = excluded.size,"
                           " mtime = excluded.mtime, signature = excluded.signature, tails = excluded.tails")
    conn.commit()


def load_scan(conn: sqlite3.Connection) -> StoredScan | None:
    """Return the most recent dedupe scan with all groups and members, or None."""
    row = conn.execute(
        "SELECT id, started_at, summary FROM scans WHERE type = 'dedupe' ORDER BY started_at DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return None

    scan_id = row["id"]
    summary = json.loads(row["summary"] or "{}")

    group_rows = conn.execute(
        "SELECT id, match FROM duplicate_groups WHERE scan_id = ? AND ignored_at IS NULL ORDER BY id",
        (scan_id,),
    ).fetchall()

    # One read for the files of every set: one per set was 603 reads for 603 sets.
    of_group: dict[int, list[sqlite3.Row]] = {}
    for m in conn.execute(
        """SELECT group_id, id, path, size, mtime, kind, width, height, suggested_keep, resolution, content_hash
           FROM duplicate_members m WHERE group_id IN (SELECT value FROM json_each(?))
             AND NOT EXISTS (SELECT 1 FROM ignored_files ig WHERE ig.content_hash = m.content_hash)
           ORDER BY suggested_keep DESC, id""",
        (json.dumps([gr["id"] for gr in group_rows]),),
    ):
        of_group.setdefault(m["group_id"], []).append(m)

    groups: list[StoredGroup] = []
    for gr in group_rows:
        member_rows = of_group.get(gr["id"], [])
        members = [
            StoredMember(
                id=m["id"],
                path=m["path"],
                size=m["size"] or 0,
                mtime=m["mtime"] or 0.0,
                kind=m["kind"] or "",
                width=m["width"] or 0,
                height=m["height"] or 0,
                suggested_keep=bool(m["suggested_keep"]),
                resolution=m["resolution"],
                content_hash=m["content_hash"] or "",
            )
            for m in member_rows
        ]
        if len(members) < 2:
            continue  # the rest were ignored ("Ignore this file"): nothing left to compare
        groups.append(StoredGroup(id=gr["id"], match=gr["match"], files=members))

    return StoredScan(id=scan_id, scanned_at=row["started_at"], summary=summary, groups=groups)


def set_match(conn: sqlite3.Connection, group_ids: list[int], match: str) -> None:
    for group_id in group_ids:
        conn.execute("UPDATE main.duplicate_groups SET match = ? WHERE id = ?", (match, group_id))
    if group_ids:
        conn.commit()


def upsert_resolution(conn: sqlite3.Connection, file_id: int, action: str) -> bool:
    """Set resolution for a duplicate_members row. Returns False if row not found."""
    return upsert_resolutions(conn, [(file_id, action)]) > 0


def upsert_resolutions(conn: sqlite3.Connection, marks: list[tuple[int, str]]) -> int:
    """Set the resolution of many duplicate_members rows, saved together. Returns how many were found."""
    updated = sum(conn.execute("UPDATE main.duplicate_members SET resolution = ? WHERE id = ?", (action, file_id)).rowcount
                  for file_id, action in marks)
    conn.commit()
    return updated


def move_members(conn: sqlite3.Connection, old: str, new: str) -> int:
    """A file moved inside this folder: its sets follow it, or it would read as deleted."""
    return conn.execute(
        "UPDATE main.duplicate_members SET path = ? WHERE id IN (SELECT id FROM duplicate_members WHERE path = ?)",
        (new, old)).rowcount


def get_trash_set(conn: sqlite3.Connection) -> list[tuple[int, str]]:
    """Return (member_id, relative_path) for all members resolved as 'trash'."""
    rows = conn.execute(
        "SELECT id, path FROM duplicate_members WHERE resolution = 'trash'"
    ).fetchall()
    return [(r["id"], r["path"]) for r in rows]


def get_members_left(conn: sqlite3.Connection, member_ids: list[int]) -> list[tuple[int, str]]:
    """(member_id, relative_path) of those of `member_ids` that are listed and not removed yet."""
    wanted = set(member_ids)
    rows = conn.execute("SELECT id, path FROM duplicate_members WHERE resolution IS NOT 'trashed'").fetchall()
    return [(r["id"], r["path"]) for r in rows if r["id"] in wanted]


def mark_members_trashed(conn: sqlite3.Connection, member_ids: list[int]) -> None:
    """After a successful trash operation, record the final state."""
    if not member_ids:
        return
    placeholders = ",".join("?" * len(member_ids))
    conn.execute(
        f"UPDATE main.duplicate_members SET resolution = 'trashed' WHERE id IN ({placeholders})",
        member_ids,
    )
    # The files are gone from disk: drop them from the index as well (their faces and open
    # review questions go with them by cascade), so no screen offers a file that is gone.
    # Face assignments are keyed by content hash, so the kept copy keeps its names.
    conn.execute(
        f"DELETE FROM main.files WHERE id IN (SELECT id FROM files WHERE path IN"
        f" (SELECT path FROM duplicate_members WHERE id IN ({placeholders})))",
        member_ids,
    )
    conn.commit()


def get_dismissed_signatures(conn: sqlite3.Connection) -> set[str]:
    """All group signatures the user has already reviewed and confirmed via
    /duplicates/confirm — a fresh scan filters these out (see
    routes/scans.py's dedupe runner)."""
    rows = conn.execute("SELECT signature FROM dedupe_dismissals").fetchall()
    return {r["signature"] for r in rows}


def add_dismissals(conn: sqlite3.Connection, rows: list[tuple[str, str, int]]) -> None:
    """Record confirmed group signatures. `rows` is (signature, match, file_count)."""
    if not rows:
        return
    now = time.time()
    for sig, match, count in rows:
        scoped.insert(conn, "dedupe_dismissals",
                      {"signature": sig, "match": match, "file_count": count, "dismissed_at": now},
                      verb="INSERT OR IGNORE")
    conn.commit()


def dismiss_group(conn: sqlite3.Connection, group_id: int) -> bool:
    """The user says one group is not duplicates: hide it now and keep it from coming back
    on a rescan unless its members change. False if the group isn't in the latest scan."""
    from mediamind.core.dedupe import group_signature

    scan = load_scan(conn)
    group = next((g for g in scan.groups if g.id == group_id), None) if scan else None
    if group is None:
        return False
    survivors = [m for m in group.files if m.resolution != "trashed"]
    add_dismissals(conn, [(group_signature([m.content_hash for m in survivors]), group.match, len(survivors))])
    mark_groups_ignored(conn, [group_id])
    return True


def mark_groups_ignored(conn: sqlite3.Connection, group_ids: list[int]) -> None:
    """Hide confirmed groups from the current scan's live view without
    deleting them — keeps the historical record of what the scan found."""
    if not group_ids:
        return
    now = time.time()
    placeholders = ",".join("?" * len(group_ids))
    conn.execute(
        f"UPDATE main.duplicate_groups SET ignored_at = ? WHERE id IN ({placeholders})",
        [now, *group_ids],
    )
    conn.commit()


def clear_dismissals(conn: sqlite3.Connection) -> int:
    """Delete every recorded dismissal signature — the inverse of
    add_dismissals(). Used by "Reset configuration" so a user who confirmed
    the wrong groups (or just wants a clean slate) can undo every prior
    "Save configuration" for this library at once."""
    cur = conn.execute("DELETE FROM main.dedupe_dismissals WHERE id IN (SELECT id FROM dedupe_dismissals)")
    conn.commit()
    return cur.rowcount


def unignore_all_groups(conn: sqlite3.Connection) -> int:
    """Un-hide every group hidden by a prior confirm, without waiting for a
    rescan. Pairs with clear_dismissals() so "Reset configuration" takes
    effect immediately in the current review list."""
    cur = conn.execute("UPDATE main.duplicate_groups SET ignored_at = NULL WHERE ignored_at IS NOT NULL AND id IN (SELECT id FROM duplicate_groups)")
    conn.commit()
    return cur.rowcount


def drop_empty_members(conn: sqlite3.Connection, dry_run: bool) -> int:
    """Files that were listed as duplicates while they were still empty (a download that had only
    just begun). Returns how many there are."""
    where = "id IN (SELECT id FROM duplicate_members WHERE size = 0)"
    if dry_run:
        return conn.execute(f"SELECT COUNT(*) FROM duplicate_members WHERE {where}").fetchone()[0]
    n = conn.execute(f"DELETE FROM main.duplicate_members WHERE {where}").rowcount
    conn.commit()
    return n


_MEMBER_FIELDS = ("path", "size", "mtime", "kind", "width", "height", "content_hash")


def add_found(conn: sqlite3.Connection, found: list[tuple[dict, dict, str]],
              keeper: Callable[[dict], tuple], now: float | None = None) -> int:
    """New duplicates a watched folder found by itself, added to the folder's latest duplicate
    check, so its Duplicates page and Suggestions show them without a new check.

    `found`: (the new file, the file it copies, "exact" | "near"), each a dict of _MEMBER_FIELDS
    (path library-relative, forward slashes). The new file joins the group the other one is in,
    or starts one with it. A group the user set aside ("not duplicates") stays set aside: the two
    start a new one. With no check yet, one is started for them. `keeper(member)`: higher is the
    copy to keep, picked again in a group nobody has answered yet. Returns how many files were
    added."""
    if not found:
        return 0
    scan_id = latest_check(conn, now)
    return _add_to(conn, scan_id, found, keeper)


def latest_check(conn: sqlite3.Connection, now: float | None = None) -> str:
    """The folder's latest duplicate check, or an empty one started for it: without any, the
    Duplicates page shows nothing, not even copies in other folders."""
    now = time.time() if now is None else now
    row = conn.execute("SELECT id FROM scans WHERE type = 'dedupe' ORDER BY started_at DESC LIMIT 1").fetchone()
    if row is None:
        scan_id = f"watch-{uuid.uuid4().hex}"
        scoped.insert(conn, "scans", {
            "id": scan_id, "type": "dedupe", "state": "succeeded", "params": json.dumps({"type": "dedupe", "from": "watch"}),
            "started_at": now, "finished_at": now, "summary": json.dumps({"from": "watch"})})
        return scan_id
    return row["id"]


def _add_to(conn: sqlite3.Connection, scan_id: str, found: list[tuple[dict, dict, str]], keeper: Callable[[dict], tuple]) -> int:
    def group_of(path: str) -> int | None:
        r = conn.execute(
            """SELECT m.group_id FROM duplicate_members m JOIN duplicate_groups g ON g.id = m.group_id
               WHERE g.scan_id = ? AND g.ignored_at IS NULL AND m.path = ?
                 AND (m.resolution IS NULL OR m.resolution != 'trashed') LIMIT 1""", (scan_id, path)).fetchone()
        return None if r is None else int(r["group_id"])

    def add(group_id: int, member: dict) -> None:
        scoped.insert(conn, "duplicate_members", {"group_id": group_id, "suggested_keep": 0,
                                                  **{k: member.get(k) for k in _MEMBER_FIELDS}})

    added = 0
    touched: set[int] = set()
    for new, other, match in found:
        if new["path"] == other["path"] or group_of(new["path"]) is not None:
            continue  # already shown
        group_id = group_of(other["path"])
        if group_id is None:
            group_id = scoped.insert(conn, "duplicate_groups", {"scan_id": scan_id, "match": match}).lastrowid
            add(group_id, other)
        elif match != "exact":
            conn.execute("UPDATE main.duplicate_groups SET match = ? WHERE id = ? AND (match = 'exact' OR ? = 'longer')",
                         (match, group_id, match))
        add(group_id, new)
        touched.add(group_id)
        added += 1

    for group_id in touched:
        members = [dict(r) for r in conn.execute(
            "SELECT id, path, size, mtime, kind, width, height, resolution FROM duplicate_members WHERE group_id = ?",
            (group_id,))]
        if any(m["resolution"] for m in members):
            continue  # the user already chose in this group
        best = max(members, key=keeper)["id"]
        conn.execute("UPDATE main.duplicate_members SET suggested_keep = (id = ?) WHERE group_id = ?", (best, group_id))
    conn.commit()
    return added
