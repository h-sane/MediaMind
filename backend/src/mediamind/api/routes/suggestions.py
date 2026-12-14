"""Everything the Suggestions page shows, in one call (docs/WATCHDOG_PLAN.md §5).

  GET /v1/suggestions

The inbox (GET /v1/inbox, which the "Copy found" window still reads) with every picture's path,
plus each folder's duplicate flags, its "is this X?" questions about pictures the watcher
picked up, and new files in one person's folder that show someone else (`misplaced`).
Before, the app asked each registered folder two or three times in a row (slow with
many folders); here the folders are read in parallel by a pool that outlives the request.
With the one index only the folders that have something waiting are read at all.
A folder still being read after WAIT_SECONDS (a vault over the network) is shown from its last
read and counted as `still_reading`, so one slow folder never holds the page up; the app asks
again a moment later. An offline folder is counted as `unreachable`, never failing the rest.
"""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, wait
from pathlib import Path

from fastapi import APIRouter, Request

from mediamind.api.routes import inbox
from mediamind.api.routes.pending import ARRIVAL_WINDOW_SECONDS, pending_matches
from mediamind.core import folder_role, misplaced, to_do, unknown_faces
from mediamind.core.reachability import is_root_reachable
from mediamind.store import global_people as gp_store
from mediamind.store import unified_overview
from mediamind.store.db import open_library_db, reads_unified
from mediamind.store.duplicate_flags import list_flags

router = APIRouter(tags=["suggestions"])
logger = logging.getLogger(__name__)

WORKERS = 8
WAIT_SECONDS = 3    # for a folder not read yet, or just answered in
QUICK_SECONDS = 0.3  # for one whose last read can be shown meanwhile
MAX_PICTURES = 60

_pool = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="suggestions")
_lock = threading.Lock()
_running: dict[str, Future] = {}
_started: dict[str, float] = {}  # library id -> when that read began
_last: dict[str, dict] = {}  # library id -> its last finished read
# The to-do list (core/to_do.py) reads every registered folder, so it is read apart from the rest
# and shown from its last read for up to TODO_FRESH seconds; any change in a folder drops it.
TODO_FRESH = 60
_todo_running: dict[str, Future] = {}
_todo_last: dict[str, tuple[float, list[dict]]] = {}  # library id -> (when read, its entries)


def forget_all() -> None:
    with _lock:
        _last.clear()
        _todo_last.clear()


def forget(library_id: str) -> None:
    """Something was changed in this folder: its last read must not be shown again."""
    with _lock:
        _last.pop(library_id, None)
        _todo_last.pop(library_id, None)


def _read(lib) -> dict:
    part = _library_part(lib)
    with _lock:
        _last[lib.id] = part
    return part


def _submit(lib) -> Future:
    """This folder's read: the one still running, or a new one (never two at once)."""
    with _lock:
        fut = _running.get(lib.id)
        if fut is None or fut.done():
            fut = _pool.submit(_read, lib)
            _running[lib.id] = fut
            _started[lib.id] = time.monotonic()
        return fut


def _library_part(lib) -> dict:
    root = Path(lib.root)
    if not is_root_reachable(root):
        return {"unreachable": True}
    conn = open_library_db(root)
    try:
        flags = list_flags(conn, root)
    finally:
        conn.close()
    return {
        "flags": [{"library_id": lib.id, "library_name": lib.name, "id": f.id,
                   "path": str(root / f.path), "match_path": str(root / f.match_path),
                   "match_type": f.match_type, "flagged_at": f.flagged_at} for f in flags],
        "pending": [{"library_id": lib.id, "library_name": lib.name, **p.model_dump()}
                    for p in pending_matches(root, arrived=True)],
    }


def _todo_read(lib) -> list[dict]:
    """This folder's lines of the to-do list (core/to_do.py); none when it can't be read now."""
    root = Path(lib.root)
    entries: list[dict] = []
    if is_root_reachable(root):
        conn = open_library_db(root)
        gp = gp_store.open_global_db()
        try:
            found = to_do.folder_entries(gp, conn, lib.id, root, inbox=lib.role == folder_role.INBOX)
            duplicates = to_do.duplicate_sets(conn)
        finally:
            gp.close()
            conn.close()
        if duplicates:
            top = next((e for e in found if e["under"] == ""), None)
            if top is None:
                found.append({"under": "", "to_move": 0, "to_check": 0})
                top = found[-1]
            top["duplicates"] = duplicates
        for e in found:
            under = e["under"]
            entries.append({"library_id": lib.id, "library_name": lib.name, "under": under,
                            "name": under.rpartition("/")[2] if under else lib.name,
                            "path": str(root / under) if under else str(root),
                            "to_move": e["to_move"], "to_check": e["to_check"],
                            "duplicates": e.get("duplicates", 0)})
    with _lock:
        _todo_last[lib.id] = (time.monotonic(), entries)
    return entries


def _todo(libraries) -> list[dict]:
    """Every folder's lines, a fresh read where the last one is stale (never two at once)."""
    waiting: list[Future] = []
    with _lock:
        for lib in libraries:
            last = _todo_last.get(lib.id)
            if last is not None and time.monotonic() - last[0] < TODO_FRESH:
                continue
            fut = _todo_running.get(lib.id)
            if fut is None or fut.done():
                fut = _pool.submit(_todo_read, lib)
                _todo_running[lib.id] = fut
            if last is None:
                waiting.append(fut)
    if waiting:
        # A folder never read yet gets a moment; a slow one shows up on a later visit.
        wait(waiting, timeout=WAIT_SECONDS)
    out: list[dict] = []
    with _lock:
        for lib in libraries:
            if lib.id in _todo_last:
                out += _todo_last[lib.id][1]
    out.sort(key=lambda e: (-(e["to_move"] + e["to_check"] + e["duplicates"]), e["name"].casefold()))
    return out


def _face_paths(registry, groups: list[dict]) -> None:
    """Each pooled face's picture (absolute path), "" when its folder can't be read now."""
    by_lib: dict[str, list[dict]] = {}
    for g in groups:
        for f in g["faces"]:
            f["path"] = ""
            by_lib.setdefault(f["library_id"], []).append(f)
    for library_id, faces in by_lib.items():
        lib = registry.get(library_id)
        if lib is None or not is_root_reachable(Path(lib.root)):
            continue
        try:
            conn = open_library_db(lib.root)
        except Exception:
            logger.exception("Suggestions: could not open %s for face pictures", lib.name)
            continue
        try:
            ids = [f["face_id"] for f in faces]
            paths = {}
            for lo in range(0, len(ids), 500):
                part = ids[lo:lo + 500]
                paths.update({r["id"]: r["path"] for r in conn.execute(
                    "SELECT f.id, fi.path FROM faces f JOIN files fi ON fi.id = f.file_id WHERE f.id IN (%s)"
                    % ",".join("?" * len(part)), part)})
        finally:
            conn.close()
        for f in faces:
            if f["face_id"] in paths:
                f["path"] = str(Path(lib.root) / paths[f["face_id"]])


def _still_filed(filed: list[dict]) -> None:
    """A picture put back by "Not them" leaves its batch. A batch whose folder can't be reached
    keeps its list (its pictures just can't be shown now)."""
    for f in filed:
        if Path(f["dest_folder"]).is_dir():
            f["sample_paths"] = [p for p in f["sample_paths"] if Path(p).is_file()]


@router.get("/suggestions")
def get_suggestions(request: Request) -> dict:
    started = time.monotonic()
    registry = request.app.state.registry
    libraries = registry.list()
    watched = [lib for lib in libraries if lib.watched]

    # One index says which folders have anything to show; opening all of them took most of the page's time.
    waiting = unified_overview.folders_waiting(time.time() - ARRIVAL_WINDOW_SECONDS) if reads_unified() else None
    futures = {_submit(lib): lib for lib in libraries if waiting is None or lib.id in waiting}

    gp = gp_store.open_global_db()
    try:
        groups, homes = inbox._recent_arrivals(gp, watched)
        filed = inbox._filed(gp, MAX_PICTURES)
        copies = inbox._copies(gp)
        unknown = unknown_faces.open_groups(gp, max_faces=MAX_PICTURES)
        maybe_same = unknown_faces.maybe_same(gp, [g["id"] for g in unknown])
        wrong_folder = misplaced.open_items(gp, registry)
    finally:
        gp.close()
    _still_filed(filed)
    _face_paths(registry, unknown)
    try:
        todo = _todo(libraries)
    except Exception:
        logger.exception("Suggestions: could not read the to-do list")
        todo = []

    done, slow = wait(futures, timeout=QUICK_SECONDS)
    with _lock:
        # A read gets WAIT_SECONDS from when it began, not from each request: a folder that takes
        # a minute must not cost every visit to the page those seconds again.
        unseen = {f: WAIT_SECONDS - (time.monotonic() - _started[futures[f].id])
                  for f in slow if futures[f].id not in _last}
    if unseen and max(unseen.values()) > 0:
        wait(unseen, timeout=max(unseen.values()))
        done = {f for f in futures if f.done()}
        slow = set(futures) - done
    flags, pending, unreachable, still_reading = [], [], 0, len(slow)
    parts = []
    for fut in done:
        lib = futures[fut]
        try:
            parts.append(fut.result())
        except Exception:
            logger.exception("Suggestions: could not read %s", lib.name)
            unreachable += 1
    for fut in slow:
        lib = futures[fut]
        logger.info("Suggestions: %s is still being read; showing its last read", lib.name)
        with _lock:
            if lib.id in _last:
                parts.append(_last[lib.id])
    for part in parts:
        if part.get("unreachable"):
            unreachable += 1
            continue
        flags += part["flags"]
        pending += part["pending"]

    elapsed = time.monotonic() - started
    logger.info("Suggestions read in %.2f s: %d folders (%d unreachable, %d still being read), %d copies, "
                "%d questions, %d new faces, %d filed batches, %d duplicate flags, %d in the wrong folder", elapsed,
                len(libraries), unreachable, still_reading, len(copies), len(pending), len(unknown), len(filed), len(flags),
                len(wrong_folder))
    return {
        "watching": {"count": len(watched), "names": [lib.name for lib in watched[:3]]},
        "filed": filed,
        "unknown_groups": unknown,
        "maybe_same": maybe_same,
        "copies": copies,
        "group_pictures": groups,
        "needs_home": homes,
        "duplicate_flags": flags,
        "pending": pending,
        "misplaced": wrong_folder,
        "to_do": todo,
        "unreachable": unreachable,
        "still_reading": still_reading,
    }
