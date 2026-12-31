"""What still waits in each folder, for the Suggestions page (docs/WATCHDOG_PLAN.md §5).

  GET /v1/notices

Only watched folders, each with its subfolders: the folder an entry names is the one its page opens
on. Suggestions is the list of notifications that are still open: one entry per thing that waits in a
folder, each opening the page where it is done (Who's who on that person, its "Needs your check"
or Group pictures, or Duplicates). An entry is never stored. Every read works it out again from
the same functions those pages use, so it goes away by itself as soon as the page has nothing
left to do there:

  person      GET /inbox/ready (folder_inbox.ready_for): ready to move, to check, other faces,
              to confirm. People with no folder of their own are not listed (nothing to do).
  review      Who's who "Needs your check": pending_matches(arrived=False).
  groups      Who's who "Group pictures": placement.library_questions.
  duplicates  The Duplicates page (duplicates.folder_duplicates), one file of each set left out:
              the folder's own sets and the pairs whose other file is in another folder.
  misplaced   New pictures that arrived in one person's own folder but name only other people
              (core/misplaced.py, recorded on arrival), one entry per person's folder, opening that
              folder. Counted again from the index on every read: a file moved or deleted, or one
              that now names the folder's owner, leaves the entry; "It belongs here" answers stay.

Besides `entries`, every folder with something waiting has one item in `folders`: the numbers of the
page's headings, which its entries can't be added up to (one picture can wait under two people, and
in "Needs your check" as well): `ready_files` (what the people's `ready` and `groups_ready` add up
to), `groups_ready` (group pictures a saved choice has a folder for) and `face_files` (different
pictures with a face to look at: needs your check, check, other faces, to confirm). A `duplicates`
entry splits its sets as the Duplicates page does (`exact`, `lookalike`), a `groups` entry lists its
pictures by who is in them (`sets`).

Before counting, files gone from disk are dropped from the index, as Who's who does when it
opens (store/missing_files.forget_missing), so a file moved or deleted in Explorer stops counting.
A folder is read again when anything in it changes (`forget`, called by api/app.py), when any job
ends (`forget_all`), and at the latest after FRESH_SECONDS. Folders are read in parallel by a pool
that outlives the request, given WAIT_SECONDS; one with no fresh read by then (still being read,
failed, or changed meanwhile) is shown from its last read, counted in still_reading so the app
asks again soon, and read again on the next request.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, wait
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from mediamind.api.routes import folder_inbox
from mediamind.api.routes.duplicates import folder_duplicates
from mediamind.api.routes.pending import pending_matches
from mediamind.core import copies, foreground, misplaced, placement
from mediamind.core.libraries import LibraryRegistry
from mediamind.core.reachability import is_root_reachable, reachable_now
from mediamind.store import global_people as gp_store
from mediamind.store.db import open_library_db
from mediamind.store.missing_files import forget_missing

router = APIRouter(tags=["notices"])
logger = logging.getLogger(__name__)

WORKERS = 3           # their heavy reads take turns anyway; more only helps while a vault lists
WAIT_SECONDS = 0.3    # a folder to be read again gets this long before the page is answered
FRESH_SECONDS = 60    # files can change outside the app: read again after this long anyway
SAMPLE = 4            # pictures shown with an entry
GROUP_SETS = 60       # the most sets of people listed for the group pictures of a folder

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


def _abs(root: Path, paths) -> list[str]:
    return [str(root / p) for p in paths]


def _duplicates(lib) -> dict | None:
    """What the folder's Duplicates page shows: `count` every file of a set but one (five pairs are 5
    and a third copy of one makes 6), `elsewhere` the sets with a copy in another folder, and its two
    lists, exact copies and everything else, each with the set it starts on."""
    try:
        shown = folder_duplicates(LibraryRegistry(), lib.id, Path(lib.root)).groups
    except HTTPException:  # never checked: the page has nothing yet
        return None
    if not shown:
        return None

    def part(groups) -> dict | None:
        return {"sets": len(groups), "files": sum(len(g.files) - 1 for g in groups),
                "bytes": sum(f.size for g in groups for f in g.files if not f.suggested_keep),
                "first": groups[0].id, "sample_paths": _first_files(lib, groups)} if groups else None

    return {"count": sum(len(g.files) - 1 for g in shown),
            "elsewhere": sum(1 for g in shown if any(f.folder is not None for f in g.files)),
            "sample_paths": _first_files(lib, shown),
            "exact": part([g for g in shown if g.match == "exact"]),
            "lookalike": part([g for g in shown if g.match != "exact"])}


def _first_files(lib, groups) -> list[str]:
    return [str(Path(lib.root) / g.files[0].path) for g in groups[:SAMPLE]]


def _group_sets(root: Path, questions) -> list[dict]:
    """The group pictures that wait, by exactly who is in them, the most pictures first."""
    sets: dict[tuple[str, ...], dict] = {}
    for q in questions:
        one = sets.setdefault(tuple(sorted(q.file.names)), {
            "names": sorted(q.file.names.values(), key=str.casefold), "count": 0, "sample_paths": []})
        one["count"] += 1
        if len(one["sample_paths"]) < SAMPLE:
            one["sample_paths"].append(str(root / q.file.path))
    return sorted(sets.values(), key=lambda s: -s["count"])[:GROUP_SETS]


def watched_folders(libraries) -> list:
    """Suggestions are about watched folders only, and each covers its subfolders: a folder watched
    inside another watched one is part of that one's entries, so nothing is listed twice."""
    watched = [lib for lib in libraries if lib.watched]
    return [lib for lib in watched if not any(copies.under(str(lib.root), str(o.root)) for o in watched if o is not lib)]


def folder_part(lib) -> dict:
    """This folder's entries, read now."""
    root = Path(lib.root)
    if not is_root_reachable(root):
        if reachable_now(root):  # shown from its last read meanwhile, and read again
            raise TimeoutError("its drive is too busy to answer")
        return {"unreachable": True, "entries": []}
    foreground.wait_for_pages()
    conn = open_library_db(root)
    try:
        try:
            if forget_missing(conn, root):
                placement.forget_named_files(lib.id)
        except sqlite3.OperationalError:
            # A scan is writing: the files gone from disk are dropped on a later read.
            logger.info("Notices: %s is busy; gone files are dropped later", lib.name)
        gp = gp_store.open_global_db()
        try:
            with foreground.behind_pages():
                questions = placement.library_questions(gp, conn, lib.id, root)
            with foreground.behind_pages():
                wrong_folder = _misplaced(gp, conn, lib, root)
        finally:
            gp.close()
    finally:
        conn.close()
    with foreground.behind_pages():
        duplicates = _duplicates(lib)
    with foreground.behind_pages():
        review = pending_matches(root, arrived=False)
    with foreground.behind_pages():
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
                        "folder": p["folder"], "leaving": p["leaving"],
                        "count": sum(counts.values()), "sample_paths": _abs(root, sample)})
    if review:
        entries.append({**base, "kind": "review", "key": f"review:{lib.id}", "count": len(review),
                        "sample_paths": [r.abs_path for r in review[:SAMPLE]]})
    if questions:
        entries.append({**base, "kind": "groups", "key": f"groups:{lib.id}", "count": len(questions),
                        "sets": _group_sets(root, questions), "sample_paths": _abs(root, [q.file.path for q in questions[:SAMPLE]])})
    if duplicates:
        entries.append({**base, "kind": "duplicates", "key": f"duplicates:{lib.id}", **duplicates})
    for owner, (name, folder, paths) in wrong_folder.items():
        entries.append({**base, "folder": folder, "kind": "misplaced", "key": f"misplaced:{lib.id}:{owner}",
                        "name": name, "count": len(paths), "sample_paths": paths[:SAMPLE]})
    groups_ready = ready["groups_ready"]
    if not entries and not groups_ready:
        return {"entries": []}
    to_look_at = {os.path.normcase(str(root / path)) for p in ready["people"]
                  for path in [c["path"] for c in p["check"]] + [c["path"] for c in p["other"]] + p["confirm"]}
    to_look_at.update(os.path.normcase(str(Path(r.abs_path))) for r in review)
    return {"entries": entries, "folder": {
        **base, "ready_files": sum(p["ready"] for p in ready["people"]) + len(groups_ready),
        "groups_ready": len(groups_ready), "groups_ready_sample": _abs(root, groups_ready[:SAMPLE]),
        "face_files": len(to_look_at)}}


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
    libraries = watched_folders(request.app.state.registry.list())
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
            waiting.append(fut)  # a folder read before shows that read when this one takes longer
    if waiting:
        wait(waiting, timeout=WAIT_SECONDS)
    entries: list[dict] = []
    folders: list[dict] = []
    unreachable = still_reading = 0
    with _lock:
        for lib in libraries:
            fut = _running.get(lib.id)
            if fut is not None and fut.done() and fut.exception() is not None:
                logger.warning("Notices: could not read %s; read again on the next request", lib.name,
                               exc_info=fut.exception())
                _running.pop(lib.id, None)
            last = _last.get(lib.id)
            if last is None or time.monotonic() - last[0] >= FRESH_SECONDS:
                still_reading += 1  # still running, failed, or overtaken by a write
            if last is None:
                continue
            if last[1].get("unreachable"):
                unreachable += 1
            entries += last[1]["entries"]
            if "folder" in last[1]:
                folders.append(last[1]["folder"])
    order = {"duplicates": 0, "misplaced": 1, "review": 2, "groups": 3, "person": 4}
    entries.sort(key=lambda e: (e["library_name"].casefold(), e["library_id"], order[e["kind"]], -e["count"]))
    folders.sort(key=lambda f: (f["library_name"].casefold(), f["library_id"]))
    logger.info("Notices read in %.2f s: %d folders, %d entries (%d unreachable, %d still being read)",
                time.monotonic() - started, len(libraries), len(entries), unreachable, still_reading)
    return {"entries": entries, "folders": folders, "unreachable": unreachable, "still_reading": still_reading}
