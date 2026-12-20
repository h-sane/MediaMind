"""Sets on the Duplicates page that reach into other folders: every copy of a file in one set,
wherever it lies, and the answers to such a set.

A folder's own sets come from its duplicate check, pairs across folders from `arrival_copies`
(core/copies.py), one row a pair. `merged` puts them together: an own set takes in the outside
copies of its files, and files here that share an exact copy outside are one set. Files are never
joined through a look-alike alone: two different pictures can each look like a third.

`remove` and `keep` answer a set by its files. Nothing is removed on the word of a stored hash:
right before, each file must be the one the page showed, and alike, by its present bytes or
picture, to a copy that stays.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from mediamind.config import fs_ops_dir
from mediamind.core import safety, video_signature
from mediamind.core.copies import Pair, Side, under
from mediamind.core.hashing import same_bytes
from mediamind.core.ingest import picture_hash
from mediamind.core.scanner import KIND_IMAGE, KIND_VIDEO, kind_of
from mediamind.store import duplicates as duplicates_store
from mediamind.store import fingerprints, inbox_writes
from mediamind.store import global_people as gp_store
from mediamind.store.db import open_library_db

logger = logging.getLogger(__name__)


@dataclass
class CopySet:
    own_id: int | None  # the folder's own set it grew from
    match: str  # "exact" | "near" | "longer"
    pairs: list[Pair] = field(default_factory=list)
    inside: dict[str, Side] = field(default_factory=dict)  # files here that are in no own set
    outside: dict[str, tuple[Side, Pair]] = field(default_factory=dict)


def _worse(a: str, b: str) -> str:
    order = ("exact", "near", "longer")
    return max(a, b, key=order.index)


def merged(own: dict[int, tuple[str, list[str]]], pairs: list[Pair]) -> tuple[list[CopySet], set[int]]:
    """`own`: set id -> (match, its files' absolute paths). Returns the sets with a file in another
    folder, and the ids of the own sets they took in."""
    key = os.path.normcase
    of_own = {key(p): own_id for own_id, (_, paths) in own.items() for p in paths}
    parent: dict[object, object] = {}

    def root(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def node(side: Side):
        own_id = of_own.get(key(side.path))
        return ("set", own_id) if own_id is not None else ("file", key(side.path))

    def split(p: Pair) -> tuple[Side, Side]:
        return (p.new, p.there) if p.new.inside else (p.there, p.new)

    # One exact copy outside joins the files here that it copies. Two own sets stay two: the check
    # that made them compared their files and did not join them.
    holds: dict[str, object] = {}
    for p in pairs:
        if p.match != "exact":
            continue
        here, outside = split(p)
        mine, other = root(node(here)), holds.get(key(outside.path))
        if other is None:
            holds[key(outside.path)] = node(here)
        elif (other := root(other)) != mine and not (mine[0] == other[0] == "set"):
            parent[other if mine[0] == "set" else mine] = mine if mine[0] == "set" else other
    sets: dict[object, CopySet] = {}
    for p in pairs:
        here, outside = split(p)
        at = root(node(here))
        own_id = at[1] if at[0] == "set" else None
        s = sets.setdefault(at, CopySet(own_id, own[own_id][0] if own_id is not None else "exact"))
        s.pairs.append(p)
        if key(here.path) not in of_own:
            s.inside.setdefault(key(here.path), here)
        s.outside.setdefault(key(outside.path), (outside, p))
    for s in sets.values():
        # A file that is an exact copy of one member and looks like another is still an exact copy.
        exact = {key(split(p)[1].path) for p in s.pairs if p.match == "exact"}
        for p in s.pairs:
            if key(split(p)[1].path) not in exact:
                s.match = _worse(s.match, p.match)
    return list(sets.values()), {s.own_id for s in sets.values() if s.own_id is not None}


# --- the answers -----------------------------------------------------------------------------

class Refused(Exception):
    """Why nothing of a set was removed, in words for the page."""


@dataclass(frozen=True)
class Target:
    path: str
    size: int
    mtime: float = 0.0
    permanent: bool = False


def _changed(f: Target) -> str | None:
    name = os.path.basename(f.path)
    try:
        st = os.stat(f.path)
    except FileNotFoundError:
        return f"{name} is gone."
    except OSError as exc:
        return f"{name} couldn't be read right now, so its drive may be busy or locked ({exc.strerror or type(exc).__name__})."
    # 2 s: FAT drives round file times that far.
    if st.st_size != f.size or f.mtime and abs(st.st_mtime - f.mtime) > 2.0:
        return f"{name} changed since it was compared."
    return None


def alike(a: Path, b: Path) -> bool:
    """Whether the two files are, right now, what a duplicate check calls copies of each other."""
    if a.stat().st_size == b.stat().st_size and same_bytes(a, b):
        return True
    kinds = {kind_of(a), kind_of(b)}
    if kinds == {KIND_IMAGE}:
        x, y = picture_hash(a), picture_hash(b)
        return bool(x and y and fingerprints.tells_apart(x)
                    and bin(int(x, 16) ^ int(y, 16)).count("1") <= fingerprints.LOOKALIKE_DISTANCE)
    if kinds != {KIND_VIDEO}:
        return False
    x, y = video_signature.compute(a), video_signature.compute(b)
    if video_signature.same_stream(x, y) or video_signature.same_video(x, y):
        return True
    (short, _), (long, path) = sorted(((x, a), (y, b)), key=lambda v: v[0].duration)
    return video_signature.continues(short, video_signature.hashes_at(path, video_signature.continue_times(short)))


def _known(gp: sqlite3.Connection, conn: sqlite3.Connection, root: Path) -> set[str]:
    """Files some duplicate check or copy check listed: the only ones a set's answer may name."""
    known = {os.path.normcase(p) for r in gp.execute("SELECT path, other_path FROM arrival_copies") for p in r}
    return known | {os.path.normcase(str(root / r["path"])) for r in conn.execute("SELECT path FROM duplicate_members")}


def remove(library_root: Path, keep: list[Target], gone: list[Target]) -> int:
    """Remove `gone` and keep `keep` (none: every copy goes). All of it is checked first, and one
    file that fails keeps the whole set. Returns how many were removed; Refused says why not."""
    if not gone:
        raise Refused("Nothing was picked to remove.")
    if {os.path.normcase(f.path) for f in keep} & {os.path.normcase(f.path) for f in gone}:
        raise Refused("A file can't be both kept and removed.")
    with closing(gp_store.open_global_db()) as gp, closing(open_library_db(library_root)) as conn:
        known = _known(gp, conn, library_root)
        for f in (*keep, *gone):
            if os.path.normcase(f.path) not in known:
                raise Refused(f"{os.path.basename(f.path)} is not in this set any more.")
            if problem := _changed(f):
                raise Refused(problem)
        for f in gone:
            if not f.permanent and not safety.recycle_bin_supported(Path(f.path)):
                raise Refused("This drive has no Recycle Bin.")
            try:
                if keep and not any(alike(Path(f.path), Path(k.path)) for k in keep):
                    raise Refused(f"{os.path.basename(f.path)} doesn't match a copy you keep.")
            except (OSError, ValueError, IndexError) as exc:
                logger.warning("copies: a file could not be compared before removing it", exc_info=True)
                raise Refused(f"{os.path.basename(f.path)} couldn't be compared ({type(exc).__name__}).") from exc
        removed, problem = [], None
        for permanent in (False, True):
            batch = [Path(f.path) for f in gone if f.permanent == permanent]
            if batch:
                report = safety.trash(batch, permanent=permanent, manifest_path=safety.new_manifest_path(fs_ops_dir(), "copy-sets"))
                removed += [e.source for e in report.entries if e.action in ("trashed", "deleted")]
                problem = problem or next((e.error for e in report.errors), None)
        _settle(gp, conn, library_root, [k.path for k in keep], removed)
    if problem:
        raise Refused(problem)
    return len(removed)


def _rows_between(gp: sqlite3.Connection) -> list[tuple[int, str, str]]:
    return [(r["id"], os.path.normcase(r["path"]), os.path.normcase(r["other_path"])) for r in gp.execute(
        "SELECT id, path, other_path FROM arrival_copies WHERE resolved IS NULL")]


def _settle(gp: sqlite3.Connection, conn: sqlite3.Connection, root: Path, kept: list[str], removed: list[str]) -> None:
    for path in removed:
        fingerprints.forget(gp, path)
    gone, stay = {os.path.normcase(p) for p in removed}, {os.path.normcase(p) for p in kept}
    for row_id, a, b in _rows_between(gp):
        if a in gone or b in gone:
            inbox_writes.resolve_arrival_copy(gp, row_id, "removed" if a in gone else "removed-other")
        elif a in stay and b in stay:
            inbox_writes.resolve_arrival_copy(gp, row_id, "kept")
    gp.commit()  # before the other connection writes: they share one file
    members = [(g, m) for g in _own_sets(conn) for m in g.files]
    duplicates_store.mark_members_trashed(conn, [m.id for _, m in members if os.path.normcase(str(root / m.path)) in gone])
    _dismiss(conn, root, stay)


def _own_sets(conn: sqlite3.Connection) -> list:
    scan = duplicates_store.load_scan(conn)
    return scan.groups if scan is not None else []


def _dismiss(conn: sqlite3.Connection, root: Path, kept: set[str]) -> None:
    for g in _own_sets(conn):
        left = [m for m in g.files if m.resolution != "trashed"]
        if sum(os.path.normcase(str(root / m.path)) in kept for m in left) >= 2:
            duplicates_store.dismiss_group(conn, g.id)


def keep(library_root: Path, paths: list[str]) -> None:
    """"Not duplicates": these files are not shown together again."""
    kept = {os.path.normcase(p) for p in paths}
    with closing(gp_store.open_global_db()) as gp, closing(open_library_db(library_root)) as conn:
        for row_id, a, b in _rows_between(gp):
            if a in kept and b in kept:
                inbox_writes.resolve_arrival_copy(gp, row_id, "kept")
        gp.commit()
        _dismiss(conn, library_root, kept)
