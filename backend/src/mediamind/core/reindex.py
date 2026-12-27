"""Keep the index right when files move between folders, so a move never costs an answer.

A moved file keeps its row when it stays inside its library. When it lands in another library,
what the user taught about it travels with it: the names on its faces (face_assignments), the Nos
(rejected_matches) and the found faces (the embeddings cache), all keyed by content hash, with
people matched by name. The file is then indexed there at once, from those caches (no decoding, no
face model), even when that folder isn't watched. A person stays one set across every folder.

Knowledge is copied, never taken away: the source keeps its rows keyed by content hash, so an Undo
that brings the file back finds its names again. Used by placement.execute_moves and by the undo
of a move (core/global_people.execute_undo), which passes the pairs the other way round.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import time
from functools import lru_cache
from pathlib import Path

from mediamind.core.faces.teach import _ensure_person
from mediamind.core.reachability import same_drive_name
from mediamind.store import face_assignments, face_writes, rejected_matches, scoped
from mediamind.store.db import open_library_db, when_free
from mediamind.store.duplicates import move_members, store_video_signatures
from mediamind.store.file_lookup import file_row_for

logger = logging.getLogger(__name__)


@lru_cache(maxsize=4096)
def _real_dir(folder: str) -> str:
    """A folder named once (a vault's drive letter -> its network name), case kept."""
    return os.path.normpath(str(same_drive_name(Path(folder))))


def _relpath(path: str, root: Path) -> str | None:
    """`path` relative to the library `root` (posix, as the index stores it), or None outside it."""
    full = _full(path)
    r = _real_dir(str(root)).rstrip("\\/")
    if not os.path.normcase(full).startswith(os.path.normcase(r) + os.sep):
        return None
    return Path(full[len(r) + 1:]).as_posix()


def _full(path: str) -> str:
    return os.path.join(_real_dir(os.path.dirname(str(path))), os.path.basename(str(path)))


def _near(roots: list[tuple], *paths: str) -> list:
    """The libraries holding one of these paths: a move concerns no other. `roots`: (library, its
    folder as compared)."""
    full = tuple(os.path.normcase(_full(p)) for p in paths)
    return [lib for lib, root in roots if any(f.startswith(root) for f in full)]


def _embeddings(conn: sqlite3.Connection, content_hash: str) -> list[tuple]:
    return [tuple(r) for r in conn.execute(
        "SELECT provider_id, vector, dim, frame_no, bbox_x1, bbox_y1, bbox_x2, bbox_y2"
        " FROM embeddings WHERE content_hash = ?", (content_hash,))]


def _knowledge(conn: sqlite3.Connection, rel: str) -> dict | None:
    """What this library knows about one file, to hand to another library."""
    f = file_row_for(conn, rel, "kind, size, mtime, content_hash, decoded_ok, phash, full_hash, width, height")
    if f is None or not f["content_hash"]:
        return None
    h = f["content_hash"]
    names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM persons WHERE name IS NOT NULL")}
    return {
        "file": dict(f),
        "video": [dict(r) for r in conn.execute(
            "SELECT size, mtime, signature, tails FROM video_signatures WHERE path = ?", (rel,))],
        "assignments": [(r["provider_id"], (r["bbox_x1"], r["bbox_y1"], r["bbox_x2"], r["bbox_y2"]),
                         names[r["person_id"]], r["source"], r["frame_no"], r["learn"])
                        for r in conn.execute("SELECT * FROM face_assignments WHERE content_hash = ?", (h,))
                        if r["person_id"] in names],
        "nos": [(r["provider_id"], (r["bbox_x1"], r["bbox_y1"], r["bbox_x2"], r["bbox_y2"]), names[r["person_id"]], r["frame_no"])
                for r in conn.execute("SELECT * FROM rejected_matches WHERE content_hash = ?", (h,))
                if r["person_id"] in names],
        "embeddings": _embeddings(conn, h),
    }


def _receive(conn: sqlite3.Connection, root: Path, rel: str, k: dict) -> int:
    """Give this library what another one knew about a file that arrived at `rel`, then index it.
    Returns the number of names (face assignments) it received."""
    from mediamind.core.ingest import ingest_path
    from mediamind.store.persons import upsert_file

    h = k["file"]["content_hash"]
    have = {r["provider_id"] for r in conn.execute("SELECT DISTINCT provider_id FROM embeddings WHERE content_hash = ?", (h,))}
    face_writes.add_embeddings(conn, h, [e for e in k["embeddings"] if e[0] not in have])
    for provider_id, bbox, name, source, frame_no, learn in k["assignments"]:
        pid = _ensure_person(conn, provider_id, name)
        existing = face_assignments.assignments_for(conn, h, provider_id)
        prior = face_assignments.find_assignment(existing, bbox, frame_no)
        if prior is None or not (prior.source == "user" and source == "cluster"):  # never weaken an answer
            face_assignments.record_assignment(conn, h, provider_id, bbox, pid, source, existing, frame_no)
            if not learn:
                kept = face_assignments.find_assignment(
                    face_assignments.assignments_for(conn, h, provider_id), bbox, frame_no)
                face_assignments.set_learn(conn, [kept.id] if kept else [], False)
    said_no = {}
    for provider_id, bbox, name, frame_no in k["nos"]:
        pid = _ensure_person(conn, provider_id, name)
        loaded = said_no.setdefault(provider_id, rejected_matches.load(conn, provider_id))
        if not rejected_matches.is_rejected(loaded, h, bbox, pid, frame_no):
            rejected_matches.record(conn, h, provider_id, bbox, pid, frame_no)
    f = k["file"]
    # The hash cache: copy2 kept size and mtime, so indexing below reads nothing from the file.
    upsert_file(conn, rel, f["kind"], f["size"], f["mtime"], h, f["decoded_ok"], phash=f["phash"],
                full_hash=f["full_hash"], width=f["width"], height=f["height"])
    for v in k["video"]:
        store_video_signatures(conn, [(rel, v["size"], v["mtime"], v["signature"])], tails=v["tails"])
    conn.commit()
    for provider_id in {e[0] for e in k["embeddings"]}:
        ingest_path(conn, root, root / rel, provider=None, provider_id=provider_id, warm_thumbnail=False)
    return len(k["assignments"])


class _Writes:
    """Saves the index changes of many files together. In the app-wide index every folder's
    connection writes under one lock, so what one wrote is saved before another writes, and at
    least every quarter of a second so that nobody waits. One save per change made moving 1,300
    files wait for the disk 2,500 times."""

    EVERY_S = 0.25

    def __init__(self) -> None:
        self._conn: sqlite3.Connection | None = None
        self._since = 0.0

    def by(self, conn: sqlite3.Connection) -> sqlite3.Connection:
        """`conn`, about to write."""
        if self._conn is not None and (self._conn is not conn or time.monotonic() - self._since > self.EVERY_S):
            self.save()
        if self._conn is None:
            self._conn, self._since = conn, time.monotonic()
        return conn

    def save(self) -> None:
        if self._conn is not None:
            self._conn.commit()
            self._conn = None


def _relocated(libs, conn_of, src: str, dest: str, stats: dict, touched: set[str], writes: _Writes) -> bool:
    """On the app-wide index, a move between registered folders changes where the file is and
    nothing else. False: not that case, so the folders are brought up to date one by one."""
    def holding(path: str):
        for lib in libs:
            rel = _relpath(path, lib.root)
            if rel is not None and (c := conn_of(lib)) is not None and scoped.folder_of(c):
                yield lib, c, rel

    arrivals = list(holding(dest))
    source = next(((lib, c, rel, row) for lib, c, rel in holding(src)
                   if (row := file_row_for(c, rel, "id, content_hash"))), None)
    if not arrivals or source is None:
        return False
    lib, c, old, row = source
    h = row["content_hash"]
    found = _embeddings(c, h) if h else []
    face_writes.relocate_file(writes.by(c), old, arrivals[0][1], arrivals[0][2])
    touched.add(lib.id)
    for there, to, _ in arrivals:
        if found:  # the folder's own copy of the embeddings, so its next scan decodes nothing
            have = {r["provider_id"] for r in to.execute("SELECT DISTINCT provider_id FROM embeddings WHERE content_hash = ?", (h,))}
            if missing := [e for e in found if e[0] not in have]:
                face_writes.add_embeddings(writes.by(to), h, missing)
        touched.add(there.id)
    stats["renamed"] += 1
    return True


def reindex_moved(registry, pairs: list[tuple[str, str]]) -> dict:
    """Fix every registered library's index after files moved from pair[0] to pair[1] (absolute
    paths). A library holding both ends renames the row; one holding only the old place drops it
    (after the others took its knowledge); one holding only the new place receives and indexes it.
    An unreachable library is skipped and logged; it catches up on its next scan."""
    from mediamind.core import example_cache, folder_choices, ignored_folders

    roots = [(lib, os.path.normcase(_real_dir(str(lib.root)).rstrip("\\/")) + os.sep) for lib in registry.list()]
    stats = {"renamed": 0, "received": 0, "names": 0, "dropped": 0, "skipped_libraries": 0}
    if not pairs:
        return stats
    conns: dict[str, sqlite3.Connection | None] = {}

    def conn_of(lib) -> sqlite3.Connection | None:
        if lib.id not in conns:
            try:
                conns[lib.id] = open_library_db(lib.root)
            except Exception:  # LibraryOffline and friends
                logger.warning("reindex: %s can't be opened, it catches up on its next scan", lib.name, exc_info=True)
                conns[lib.id] = None
                stats["skipped_libraries"] += 1
        return conns[lib.id]

    touched: set[str] = set()
    writes = _Writes()
    try:
        for src, dest in pairs:
            known = None
            leaving = []
            libs = _near(roots, src, dest)
            # Moved out of a folder, its set there ends; core/copies.py pairs it with what stayed.
            for lib in libs:
                old, new = _relpath(src, lib.root), _relpath(dest, lib.root)
                if old is not None and new is not None and (c := conn_of(lib)) is not None:
                    move_members(writes.by(c), old, new)
            if _relocated(libs, conn_of, src, dest, stats, touched, writes):
                continue
            for lib in libs:
                old, new = _relpath(src, lib.root), _relpath(dest, lib.root)
                if old is None or (c := conn_of(lib)) is None:
                    continue
                if new is not None:
                    renamed = face_writes.move_file_path(writes.by(c), old, new)
                    if renamed:
                        stats["renamed"] += 1
                        touched.add(lib.id)
                else:
                    known = known or _knowledge(c, old)
                    leaving.append((lib, c, old))
            for lib in libs:
                new = _relpath(dest, lib.root)
                if new is None or _relpath(src, lib.root) is not None or known is None:
                    continue
                c = conn_of(lib)
                if c is None:
                    continue
                writes.save()  # _receive saves, or takes back, what is its own
                try:
                    stats["names"] += when_free(c, lambda: _receive(c, lib.root, new, known))
                    stats["received"] += 1
                    touched.add(lib.id)
                except sqlite3.Error:
                    c.rollback()
                    logger.warning("reindex: %s couldn't take in %s", lib.name, Path(dest).name, exc_info=True)
            for lib, c, old in leaving:
                dropped = face_writes.forget_file(writes.by(c), old)
                if dropped:
                    stats["dropped"] += 1
                    touched.add(lib.id)
        writes.save()
    finally:
        for c in conns.values():
            if c is not None:
                c.close()
    if touched:
        example_cache.refresh(registry, sorted(touched))
    # A file put into an ignored folder is out of the index like the rest there.
    if into := sorted({folder for _, dest in pairs if (folder := folder_choices.ignored_at(dest))}):
        ignored_folders.take_out(registry, into)
    # Into a folder kept for duplicates only its faces stay behind; out of one they count again.
    if into := sorted({folder for _, dest in pairs if (folder := folder_choices.duplicates_only_at(dest))}):
        ignored_folders.take_faces_out(registry, into)
    no_faces = folder_choices.no_faces_test()
    if out_of := [dest for src, dest in pairs if no_faces(src) and not no_faces(dest) and not folder_choices.ignored_at(dest)]:
        ignored_folders.faces_found_before(registry, out_of)
    logger.info("reindex after moving %d file(s): %d renamed, %d indexed where they landed (%d names carried),"
                " %d dropped where they left, %d folder(s) unreachable", len(pairs), stats["renamed"],
                stats["received"], stats["names"], stats["dropped"], stats["skipped_libraries"])
    return stats
