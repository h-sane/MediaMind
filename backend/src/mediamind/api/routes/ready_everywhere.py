"""Each person's pictures that are ready to move, from every folder at once (Suggestions stage 2).

  GET  /v1/people/ready-everywhere          per person: how many are ready, and in which folders
  POST /v1/people/move-everywhere           {person, library_ids?} -> job "people-move-everywhere"

Move in one folder takes only that folder's files (folder_inbox.move, the Move page). This is
the deliberate other button: "Move from all folders" for one person, which runs that same
per-folder move in every folder where the person has pictures ready, one folder after another.
Each folder is still its own undoable batch, read from its own index, and a folder busy with
another job is skipped and reported, never waited on for long.

Counts only, like the Move page: nothing on disk is read until the move itself, where pictures
already in the person's folder are found and handed back as copies to compare.
"""

from __future__ import annotations

import contextlib
import logging
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from mediamind.api.routes.folder_inbox import _plan
from mediamind.core import folder_role, move_copies, placement
from mediamind.core.faces import teach
from mediamind.core.jobs import FolderBusy, FolderTaken
from mediamind.core.reachability import is_root_reachable
from mediamind.store import global_people as gp_store
from mediamind.store import unified_overview
from mediamind.store.db import open_library_db, reads_unified

logger = logging.getLogger(__name__)

router = APIRouter(tags=["ready-everywhere"])

WAIT_SECONDS = 5  # a folder still being read after this is counted as still_reading
BUSY_WAIT_SECONDS = 10  # how long the move waits for the watcher's own work in one folder
JOB_TYPE = "people-move-everywhere"

_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ready-everywhere")


class MoveEverywhereIn(BaseModel):
    person: str
    library_ids: list[str] | None = None  # the folders the user saw; None: every folder


def _ready_in(lib, primaries: dict[str, str], rules, settled) -> dict[str, tuple[str, int]]:
    """name key -> (name as shown, pictures of them alone ready to move) in this one folder, which
    is what their Move takes."""
    root = Path(lib.root)
    if not is_root_reachable(root):
        return {}
    conn = open_library_db(root)
    try:
        files = placement.loose(placement._named_files(conn, lib.id, root), primaries, placement.scope(root))
        moves, _ = placement.classify(files, primaries, rules, settled=settled)
        # As the move itself (folder_inbox._split): a guest's file waits for the user's confirm.
        if lib.role != folder_role.INBOX:
            gp = gp_store.open_global_db()
            try:
                moves, _ = placement.waiting_confirm(moves, root, placement.confirmed_moves(gp, conn))
            finally:
                gp.close()
    finally:
        conn.close()
    out: dict[str, tuple[str, int]] = {}
    for m in moves:
        if len(m.file.names) > 1:
            continue
        for key, name in m.file.names.items():
            shown, n = out.get(key, (name, 0))
            out[key] = (shown, n + 1)
    return out


@router.get("/people/ready-everywhere")
def ready_everywhere(request: Request) -> dict:
    registry = request.app.state.registry
    libraries = registry.list()
    gp = gp_store.open_global_db()
    try:
        primaries = placement.primary_folders(gp)
        rules = placement.group_rules(gp)
        settled = placement.settled_groups(gp)
    finally:
        gp.close()
    if reads_unified():
        # One index says which folders hold anyone named; Move takes nothing from the others.
        nobody = unified_overview.folders_with_nobody_named(libraries)
        libraries = [lib for lib in libraries if lib.id not in nobody]
    futures = {_pool.submit(_ready_in, lib, primaries, rules, settled): lib for lib in libraries}
    done, slow = wait(futures, timeout=WAIT_SECONDS)
    people: dict[str, dict] = {}
    unreachable = 0
    for fut in done:
        lib = futures[fut]
        try:
            counts = fut.result()
        except Exception:
            logger.exception("Ready everywhere: could not read %s", lib.name)
            unreachable += 1
            continue
        if not counts and not is_root_reachable(Path(lib.root)):
            unreachable += 1
        for key, (name, n) in counts.items():
            p = people.setdefault(key, {"name": name, "folder": primaries.get(key), "ready": 0, "folders": []})
            p["ready"] += n
            p["folders"].append({"library_id": lib.id, "library_name": lib.name, "ready": n})
    out = [p for p in people.values() if p["ready"]]
    for p in out:
        p["folders"].sort(key=lambda f: (-f["ready"], f["library_name"].casefold()))
    out.sort(key=lambda p: (-len(p["folders"]), -p["ready"], p["name"].casefold()))
    return {"people": out, "unreachable": unreachable, "still_reading": len(slow)}


@router.post("/people/move-everywhere", status_code=202)
def move_everywhere(body: MoveEverywhereIn, request: Request):
    """Move one person's ready pictures out of every folder (or the folders the user saw) into
    their folder. One folder at a time; each is its own undoable batch."""
    from mediamind.api.routes import suggestions
    from mediamind.api.routes.global_people import _invalidate_cache
    from mediamind.api.routes.organize import _snapshot

    registry, jm = request.app.state.registry, request.app.state.job_manager
    key = teach.name_key(body.person)
    if not key:
        raise HTTPException(status_code=422, detail="person is required")
    gp = gp_store.open_global_db()
    try:
        dest = placement.primary_folders(gp).get(key)
    finally:
        gp.close()
    if not dest:
        raise HTTPException(status_code=409, detail=f"{body.person} has no folder yet.")
    libraries = registry.list()
    if body.library_ids is not None:
        wanted = set(body.library_ids)
        libraries = [lib for lib in libraries if lib.id in wanted]
    if not libraries:
        raise HTTPException(status_code=404, detail="None of those folders is known.")
    running = jm.running_for("", JOB_TYPE)
    if running:
        raise HTTPException(status_code=409, detail="A move from all folders is still running. Try again when it's done.")

    def runner(ctx) -> dict:
        folders, moved, planned, errors, copies = [], 0, 0, [], []
        for i, lib in enumerate(libraries):
            if ctx.cancelled():
                break
            entry = {"library_id": lib.id, "library_name": lib.name, "moved": 0, "skipped": None}
            folders.append(entry)
            ctx.report_progress(i, len(libraries), "folder", folder=lib.path)
            if not is_root_reachable(Path(lib.root)):
                entry["skipped"] = "unreachable"
                continue
            taken = contextlib.ExitStack()
            try:
                busy = jm.blocking_for(lib.id, timeout=BUSY_WAIT_SECONDS)
                if not busy:
                    taken.enter_context(jm.mark_busy(lib.id, "people-move"))
            except (FolderBusy, FolderTaken) as exc:
                busy = exc.job
            if busy:
                entry["skipped"] = f"busy: {busy.type}"
                continue
            with taken:
                moves, there, summary = _plan(registry, lib, body.person, None, None)
                move_copies.send(registry, there)
                copies += summary["already_there_files"]
                if not moves:
                    continue
                planned += len(moves)
                g = gp_store.open_global_db()
                try:
                    res = placement.execute_moves(
                        g, registry, moves, label="everywhere-" + key, should_cancel=ctx.cancelled,
                        on_progress=lambda d, t, name=lib.path: ctx.report_progress(d, t, "moving", folder=name))
                finally:
                    g.close()
            entry["moved"] = res.get("moved", 0)
            moved += entry["moved"]
            errors += res.get("errors", [])
            suggestions.forget(lib.id)
            if res.get("cancelled"):  # this folder's batch was put back; the rest are left as they are
                break
        _invalidate_cache()
        logger.info("move everywhere: %s, %d of %d moved from %d folders", body.person, moved, planned, len(folders))
        return {"person": body.person, "folder": dest, "planned": planned, "moved": moved, "errors": errors,
                "folders": folders, "already_there_files": copies}

    job = jm.start("", JOB_TYPE, runner, folder=libraries[0].path, person=body.person)
    _invalidate_cache()
    return _snapshot(job)
