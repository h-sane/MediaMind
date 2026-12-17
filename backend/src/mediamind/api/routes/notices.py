"""What still waits in each folder, for the Suggestions page (docs/WATCHDOG_PLAN.md §5).

  GET /v1/notices

Suggestions is the list of notifications that are still open: one entry per thing that waits in a
folder, each opening the page where it is done (Who's who on that person, its "Needs your check"
or Group pictures, or Duplicates). An entry is never stored. Every read works it out again from
the same functions those pages use, so it goes away by itself as soon as the page has nothing
left to do there:

  person      GET /inbox/ready (folder_inbox.ready_for): ready to move, to check, other faces,
              to confirm. People with no folder of their own are not listed (nothing to do).
  review      Who's who "Needs your check": pending_matches(arrived=False).
  groups      Who's who "Group pictures": placement.library_questions.
  duplicates  The Duplicates page: its copies still on disk, one of each set left out (a watched
              folder adds new ones to it as they land, core/arrivals.py).
  misplaced   New pictures that arrived in one person's own folder but name only other people
              (core/misplaced.py, recorded on arrival), one entry per person's folder, opening that
              folder. Counted again from the index on every read: a file moved or deleted, or one
              that now names the folder's owner, leaves the entry; "It belongs here" answers stay.

Before counting, files gone from disk are dropped from the index, as Who's who does when it
opens (store/missing_files.forget_missing), so a file moved or deleted in Explorer stops counting.
A folder is read again when anything in it changes (`forget`, called by api/app.py), when any job
ends (`forget_all`), and at the latest after FRESH_SECONDS. Folders are read in parallel by a pool
that outlives the request, given WAIT_SECONDS; one still being read after that is shown from its
last read and read again on the next request.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, wait
from pathlib import Path

from fastapi import APIRouter, Request

from mediamind.api.routes import folder_inbox
from mediamind.api.routes.pending import pending_matches
from mediamind.core import misplaced, placement
from mediamind.core.arrivals import confirmed
from mediamind.core.libraries import LibraryRegistry
from mediamind.core.reachability import is_root_reachable
from mediamind.store import global_people as gp_store
from mediamind.store.db import open_library_db
from mediamind.store.duplicates import load_scan
from mediamind.store.missing_files import forget_missing

router = APIRouter(tags=["notices"])
logger = logging.getLogger(__name__)

WORKERS = 8
WAIT_SECONDS = 3      # a folder never read yet gets this long before the page is answered
FRESH_SECONDS = 60    # files can change outside the app: read again after this long anyway
SAMPLE = 4            # pictures shown with an entry

_pool = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="notices")
_lock = threading.Lock()
_running: dict[str, Future] = {}
_last: dict[str, tuple[float, dict]] = {}  # library id -> (when read, its part)
_epoch: dict[str, int] = {}  # library id -> how many times it was forgotten; "" counts forget_all


def forget_all() -> None:
    with _lock:
        _epoch[""] = _epoch.get("", 0) + 1
        for key, (_, part) in list(_last.items()):
            _last[key] = (float("-inf"), part)


def forget(library_id: str) -> None:
    """Something changed in this folder: read it again before it is shown. Its last read is kept
    only for a read that takes longer than WAIT_SECONDS, so an entry doesn't blink out meanwhile."""
    with _lock:
        _epoch[library_id] = _epoch.get(library_id, 0) + 1
        if library_id in _last:
            _last[library_id] = (float("-inf"), _last[library_id][1])


def _present(root: Path, paths: list[str]) -> set[str]:
    """Which of these library-relative paths are still on disk: one listing per folder."""
    by_folder: dict[str, list[str]] = {}
    for p in paths:
        by_folder.setdefault(os.path.dirname(p.replace("\\", "/")), []).append(p)
    found: set[str] = set()
    for folder, files in by_folder.items():
        try:
            names = {e.name.casefold() for e in os.scandir(root / folder)}
        except OSError:
            continue
        found.update(p for p in files if os.path.basename(p.replace("\\", "/")).casefold() in names)
    return found


def _abs(root: Path, paths) -> list[str]:
    return [str(root / p) for p in paths]


def _duplicates(root: Path, conn: sqlite3.Connection) -> tuple[int, list[str]]:
    """Duplicates the Duplicates page still shows: in each set of two or more files not sent to the
    Recycle Bin, not set aside and still on disk, every file but one (a copy deleted in Explorer
    ends its set). Five pairs are 5; a third copy of one makes 6."""
    scan = load_scan(conn)
    if scan is None:
        return 0, []
    sets = [[m.path for m in g.files if m.resolution != "trashed"] for g in scan.groups]
    sets = [s for s in sets if len(s) >= 2]
    there = _present(root, [p for s in sets for p in s])
    sets = [[p for p in s if p in there] for s in sets]
    sets = [s for s in sets if len(s) >= 2]
    return sum(len(s) - 1 for s in sets), [s[0] for s in sets[:SAMPLE]]


def _copies_elsewhere(gp: sqlite3.Connection, library_id: str, root: Path) -> list[str]:
    """New files that arrived in this folder and copy a file in another folder, still undecided and
    both still on disk: they count toward this folder's duplicates (where the new file landed, so
    one copy is counted once), and its Duplicates page lists them above its own sets."""
    out = []
    libs = {lib.id: lib for lib in LibraryRegistry().list()}
    for r in gp.execute("SELECT path, other_path, other_library_id FROM arrival_copies WHERE resolved IS NULL AND size != 0 AND library_id = ?"
                        " ORDER BY at DESC, id DESC", (library_id,)):
        if placement.within(r["other_path"], str(root)):
            continue  # on the Duplicates page's own sets
        if confirmed(libs, r["other_path"], r["other_library_id"]) and os.path.isfile(r["path"]):
            out.append(r["path"])
    return out


def folder_part(lib) -> dict:
    """This folder's entries, read now."""
    root = Path(lib.root)
    if not is_root_reachable(root):
        return {"unreachable": True, "entries": []}
    conn = open_library_db(root)
    try:
        try:
            if forget_missing(conn, root):
                placement.forget_named_files(lib.id)
        except sqlite3.OperationalError:
            # A scan is writing: the files gone from disk are dropped on a later read.
            logger.info("Notices: %s is busy; gone files are dropped later", lib.name)
        duplicates, duplicate_sample = _duplicates(root, conn)
        gp = gp_store.open_global_db()
        try:
            elsewhere = _copies_elsewhere(gp, lib.id, root)
            questions = placement.library_questions(gp, conn, lib.id, root)
            wrong_folder = _misplaced(gp, conn, lib, root)
        finally:
            gp.close()
    finally:
        conn.close()
    review = pending_matches(root, arrived=False)
    ready = folder_inbox.ready_for(lib)

    base = {"library_id": lib.id, "library_name": lib.name, "path": str(root)}
    entries: list[dict] = []
    for p in ready["people"]:
        counts = {"ready": p["ready"], "check": len(p["check"]), "other": len(p["other"]),
                  "confirm": len(p["confirm"])}
        if not any(counts.values()):
            continue
        sample = (p["ready_sample"] + [c["path"] for c in p["check"]] + [c["path"] for c in p["other"]]
                  + p["confirm"])[:SAMPLE]
        entries.append({**base, "kind": "person", "key": f"person:{lib.id}:{p['name'].casefold()}",
                        "person_id": p["person_id"], "name": p["name"], **counts,
                        "count": sum(counts.values()), "sample_paths": _abs(root, sample)})
    if review:
        entries.append({**base, "kind": "review", "key": f"review:{lib.id}", "count": len(review),
                        "sample_paths": [r.abs_path for r in review[:SAMPLE]]})
    if questions:
        entries.append({**base, "kind": "groups", "key": f"groups:{lib.id}", "count": len(questions),
                        "sample_paths": _abs(root, [q.file.path for q in questions[:SAMPLE]])})
    if duplicates or elsewhere:
        entries.append({**base, "kind": "duplicates", "key": f"duplicates:{lib.id}", "count": duplicates + len(elsewhere),
                        "elsewhere": len(elsewhere), "sample_paths": (_abs(root, duplicate_sample) + elsewhere)[:SAMPLE]})
    for owner, (name, folder, paths) in wrong_folder.items():
        entries.append({**base, "folder": folder, "kind": "misplaced", "key": f"misplaced:{lib.id}:{owner}",
                        "name": name, "count": len(paths), "sample_paths": paths[:SAMPLE]})
    return {"entries": entries}


def _misplaced(gp: sqlite3.Connection, conn: sqlite3.Connection, lib, root: Path) -> dict[str, tuple[str, str, list[str]]]:
    """Owner name key -> (owner's name, owner's folder, absolute paths) for the pictures recorded as
    arriving in that person's folder that, by the index now, still sit there naming only others."""
    waiting = {r["path"].casefold() for r in gp.execute(
        "SELECT path FROM misplaced_arrivals WHERE resolved IS NULL AND library_id = ?", (lib.id,))}
    if not waiting:
        return {}
    primaries = placement.primary_folders(gp)
    names = None
    out: dict[str, tuple[str, str, list[str]]] = {}
    for f, owner in misplaced.find(placement._named_files(conn, lib.id, root), primaries):
        path = str(f.abs_path)
        if path.casefold() not in waiting:
            continue
        if names is None:
            names = misplaced._display_names(gp)
        out.setdefault(owner, (names.get(owner, owner), primaries[owner], []))[2].append(path)
    return out


def _stamp(library_id: str) -> tuple[int, int]:
    return _epoch.get(library_id, 0), _epoch.get("", 0)


def _read(lib) -> dict:
    with _lock:
        before = _stamp(lib.id)
    part = folder_part(lib)
    with _lock:
        # A write that came in while this read ran may not be in it: show it, but read again.
        _last[lib.id] = (time.monotonic() if _stamp(lib.id) == before else float("-inf"), part)
    return part


@router.get("/notices")
def get_notices(request: Request) -> dict:
    started = time.monotonic()
    libraries = request.app.state.registry.list()
    waiting: list[Future] = []
    with _lock:
        for lib in libraries:
            last = _last.get(lib.id)
            if last is not None and time.monotonic() - last[0] < FRESH_SECONDS:
                continue
            fut = _running.get(lib.id)
            if fut is None or fut.done():
                fut = _pool.submit(_read, lib)
                _running[lib.id] = fut
            waiting.append(fut)
    if waiting:
        wait(waiting, timeout=WAIT_SECONDS)
    entries: list[dict] = []
    unreachable = still_reading = 0
    with _lock:
        for lib in libraries:
            fut = _running.get(lib.id)
            if fut is not None and fut.done() and fut.exception() is not None:
                logger.warning("Notices: could not read %s: %s", lib.name, fut.exception())
                _running.pop(lib.id, None)
            if fut is not None and not fut.done():
                still_reading += 1
            last = _last.get(lib.id)
            if last is None:
                continue
            if last[1].get("unreachable"):
                unreachable += 1
            entries += last[1]["entries"]
    order = {"duplicates": 0, "misplaced": 1, "review": 2, "groups": 3, "person": 4}
    entries.sort(key=lambda e: (e["library_name"].casefold(), e["library_id"], order[e["kind"]], -e["count"]))
    logger.info("Notices read in %.2f s: %d folders, %d entries (%d unreachable, %d still being read)",
                time.monotonic() - started, len(libraries), len(entries), unreachable, still_reading)
    return {"entries": entries, "unreachable": unreachable, "still_reading": still_reading}
