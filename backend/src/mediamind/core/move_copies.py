"""A file that is about to move into a folder already holding an exact copy of it.

Copies are dealt with in one place, the Duplicates page. What it already lists is not ready to move
(`listed`), and a copy met only during a move (one that came about since the last check, or in a
folder MediaMind never scanned) stays where it is and is put on that page (`send`). A pair the user
said to keep there moves like any other file: they have seen it.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from mediamind.core import copies, placement
from mediamind.core.dedupe import group_signature
from mediamind.core.reachability import same_drive_name
from mediamind.store import duplicates, fingerprints
from mediamind.store import global_people as gp_store
from mediamind.store.db import open_library_db, when_free

logger = logging.getLogger(__name__)


def _key(path) -> str:
    return os.path.normcase(str(same_drive_name(Path(path))))


def _pair(a, b) -> frozenset[str]:
    return frozenset((_key(a), _key(b)))


def split(moves: list[placement.Placement], on_progress=None) -> tuple[list[placement.Placement], list[placement.Placement]]:
    """(what moves, what stays because its exact copy is already there)."""
    go, there = placement.already_there(moves, on_progress)
    if not there:
        return go, there
    with closing(gp_store.open_global_db()) as gp:
        kept = {_pair(r["path"], r["other_path"])
                for r in gp.execute("SELECT path, other_path FROM arrival_copies WHERE resolved = 'kept'")}
    dismissed: dict[str, set[str]] = {}
    for m in there:
        root = str(m.file.library_root)
        if root not in dismissed:
            with closing(open_library_db(Path(root))) as conn:
                dismissed[root] = duplicates.get_dismissed_signatures(conn)
    stay = []
    for m in there:
        own = copies.under(str(same_drive_name(Path(m.existing))), str(m.file.library_root))
        if (_pair(m.file.abs_path, m.existing) in kept
                or own and any(group_signature([m.file.content_hash] * n) in dismissed[str(m.file.library_root)] for n in range(2, 8))):
            go.append(replace(m, existing=""))
        else:
            stay.append(m)
    return go, stay


def send(registry, there: list[placement.Placement]) -> int:
    """Put these on the Duplicates page, those it does not list yet. Returns how many wait there."""
    from mediamind.core import arrivals

    if not there:
        return 0
    fingerprints.flush()
    with closing(gp_store.open_global_db()) as gp:
        known = {_pair(r["path"], r["other_path"])
                 for r in gp.execute("SELECT path, other_path FROM arrival_copies WHERE resolved IS NULL")}
        own: dict[Path, list[tuple[Path, Path, str]]] = {}
        apart: dict[str, list[fingerprints.Copy]] = {}
        for m in there:
            f, twin = m.file, same_drive_name(Path(m.existing))
            if copies.under(str(twin), str(f.library_root)):
                own.setdefault(Path(f.library_root), []).append((Path(f.abs_path), twin, f.content_hash))
            elif _pair(f.abs_path, twin) not in known:
                holds = max((lib for lib in registry.list() if copies.under(str(twin), str(lib.root))),
                            key=lambda lib: len(str(lib.root)), default=None)
                arrival = fingerprints.Arrival(str(f.abs_path), f.content_hash, f.size, None, f.library_id)
                apart.setdefault(f.library_id, []).append(
                    fingerprints.Copy(arrival, "exact", str(twin), holds.id if holds else None))
        for library_id, found in apart.items():
            when_free(gp, lambda: arrivals.record_copies(gp, registry, library_id, found))
    for root in {Path(m.file.library_root) for m in there} - set(own):
        with closing(open_library_db(root)) as conn:
            when_free(conn, lambda: (duplicates.latest_check(conn), conn.commit()))
    for root, pairs in own.items():
        with closing(open_library_db(root)) as conn:
            found = [(_member(conn, root, new, same), _member(conn, root, old, same), "exact") for new, old, same in pairs]
            when_free(conn, lambda: duplicates.add_found(conn, found, arrivals._keeper))
    logger.info("%d files stayed: their folder has an exact copy; they are on Duplicates", len(there))
    return len(there)


def _member(conn: sqlite3.Connection, root: Path, path: Path, content_hash: str) -> dict:
    """The file as Duplicates lists it: from the index, or from the disk when it was never scanned."""
    from mediamind.core import arrivals
    from mediamind.core.scanner import kind_of

    rel = copies.relative(str(path), str(root))
    if (known := arrivals._member(conn, root, rel)) is not None:
        return known
    st = path.stat()
    return {"path": rel, "size": st.st_size, "mtime": st.st_mtime, "kind": kind_of(path), "width": 0, "height": 0,
            "content_hash": content_hash}


def listed(gp: sqlite3.Connection, conn: sqlite3.Connection, root: Path, moves: list[placement.Placement]) -> set[str]:
    """The files (library-relative) among `moves` whose exact copy in the folder they would go to is
    already waiting on Duplicates. From the index, but a copy that is gone since does not count."""
    if not moves:
        return set()
    twins: dict[str, set[str]] = {}
    for r in gp.execute("SELECT path, other_path FROM arrival_copies WHERE resolved IS NULL AND kind = 'exact'"):
        for a, b in ((r["path"], r["other_path"]), (r["other_path"], r["path"])):
            twins.setdefault(os.path.normcase(a), set()).add(b)
    sets: dict[tuple, list[str]] = {}
    for r in conn.execute("""SELECT m.path, m.group_id, m.content_hash FROM duplicate_members m
                             JOIN duplicate_groups g ON g.id = m.group_id
                             WHERE g.ignored_at IS NULL AND m.content_hash IS NOT NULL AND m.resolution IS NOT 'trashed'
                               AND g.scan_id = (SELECT id FROM scans WHERE type = 'dedupe' ORDER BY started_at DESC LIMIT 1)"""):
        sets.setdefault((r["group_id"], r["content_hash"]), []).append(str(root / r["path"]))
    for paths in sets.values():
        for p in paths:
            twins.setdefault(os.path.normcase(p), set()).update(x for x in paths if x != p)
    presence = copies.Presence([])
    return {m.file.path for m in moves
            if any(placement.inside(t, m.dest) and presence.state(t) != copies.GONE
                   for t in twins.get(os.path.normcase(str(m.file.abs_path)), ()))}
