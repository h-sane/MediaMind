"""Answers to "In Kestrel's folder, but it shows Willow" (core/misplaced.py).

  POST /v1/inbox/misplaced/{id}/keep   it belongs here: never asked about again
  POST /v1/inbox/misplaced/{id}/move   move it to the one person's folder it shows (a job)

The move is the same copy-then-delete, journaled and undoable move every other move uses
(placement.execute_moves). Only a file that shows exactly one person with a folder can be moved
from here; anything else is the user's call in Who's who.
"""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from mediamind.core import misplaced, move_copies, placement
from mediamind.store import global_people as gp_store
from mediamind.store.db import open_library_db
from mediamind.store.file_lookup import file_rows_for

router = APIRouter(tags=["inbox"])
logger = logging.getLogger(__name__)

MOVE_LABEL = "misplaced-move"


def _row(gp, item_id: int):
    row = misplaced.get(gp, item_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Already answered, or unknown")
    return row


@router.post("/inbox/misplaced/{item_id}/keep")
def keep(item_id: int) -> dict:
    gp = gp_store.open_global_db()
    try:
        _row(gp, item_id)
        misplaced.resolve(gp, item_id, misplaced.KEPT)
    finally:
        gp.close()
    logger.info("misplaced %d: kept where it is", item_id)
    return {"status": "ok"}


def _placement(registry, row) -> placement.Placement:
    """The one move this answer makes, checked against the index as it is now."""
    lib = registry.get(row["library_id"])
    if lib is None:
        raise HTTPException(status_code=409, detail="That folder is no longer in MediaMind.")
    path = Path(row["path"])
    if not path.is_file():
        raise HTTPException(status_code=409, detail="The file is no longer there.")
    try:
        rel = path.relative_to(lib.root).as_posix()
    except ValueError:
        raise HTTPException(status_code=409, detail="The file is no longer in that folder.")
    gp = gp_store.open_global_db()
    conn = open_library_db(lib.root)
    try:
        ids = [r["id"] for r in file_rows_for(conn, [rel])]
        named = placement._named_files(conn, lib.id, lib.root, ids) if ids else []
        primaries = placement.primary_folders(gp)
    finally:
        conn.close()
        gp.close()
    if len(named) != 1 or len(named[0].names) != 1:
        raise HTTPException(status_code=409, detail="It shows more than one person now. Answer it in Who's who.")
    f = named[0]
    dest = primaries.get(next(iter(f.names)))
    if not dest:
        raise HTTPException(status_code=409, detail=f"{next(iter(f.names.values()))} has no folder yet.")
    return placement.Placement(f, dest)


@router.post("/inbox/misplaced/{item_id}/move")
def move(item_id: int, request: Request) -> dict:
    registry, jm = request.app.state.registry, request.app.state.job_manager
    gp = gp_store.open_global_db()
    try:
        row = _row(gp, item_id)
    finally:
        gp.close()
    plan = _placement(registry, row)
    running = jm.blocking_for(row["library_id"])
    if running:
        raise HTTPException(status_code=409, detail=f"A {running.type} job is still running there. Try again when it's done.")

    def runner(ctx) -> dict:
        g = gp_store.open_global_db()
        try:
            moves, there = move_copies.split([plan])
            if there:  # the same file is already in that folder: it stays, and waits on Duplicates
                move_copies.send(registry, there)
                return {"moved": 0, "already_there": 1}
            res = placement.execute_moves(g, registry, moves, label=MOVE_LABEL,
                                          on_progress=lambda d, t: ctx.report_progress(d, t, "moving"),
                                          should_cancel=ctx.cancelled)
            if res["moved"]:
                misplaced.resolve(g, item_id, misplaced.MOVED)
            return {"moved": res["moved"], "already_there": 0}
        finally:
            g.close()

    job = jm.start(row["library_id"], "misplaced-move", runner, folder=plan.file.abs_path.parent)
    logger.info("misplaced %d: moving to %s", item_id, plan.dest)
    return {"status": "started", "job_id": job.id}
