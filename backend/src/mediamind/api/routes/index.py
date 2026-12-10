"""The switch to one index, and what it leaves for the user to settle (ADR-0013).

Plain `def` routes: each can take minutes on a large index, so the app waits for them with no
time limit.
"""

from __future__ import annotations

import logging
import os
import threading
from contextlib import closing

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from mediamind.core.libraries import LibraryRegistry
from mediamind.store import settle, switch
from mediamind.store.migrate_index import MigrationError, migrate
from mediamind.store.unified_views import open_index

logger = logging.getLogger(__name__)
router = APIRouter()


class Answer(BaseModel):
    answer: str


def _restart_soon() -> None:
    """The app starts an engine that exits again, so nothing from before the switch stays open."""
    threading.Timer(1.0, os._exit, [0]).start()


@router.get("/index")
def index_state() -> dict:
    return switch.state()


@router.post("/index/preview")
def preview(request: Request) -> dict:
    """What a switch would carry. Changes nothing."""
    try:
        return {"report": migrate(LibraryRegistry())}
    except MigrationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/index/switch")
def do_switch(request: Request) -> dict:
    state = request.app.state
    busy = state.job_manager.active_jobs()
    if busy:
        raise HTTPException(status_code=409, detail="Wait for the work in the bottom bar to finish, then try again.")
    for name in ("watcher", "ingest_worker", "example_refresher"):
        worker = getattr(state, name, None)
        if worker is not None:
            worker.stop()
    try:
        report = switch.switch(LibraryRegistry())
    except (switch.SwitchError, MigrationError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    finally:
        _restart_soon()
    return {"report": report}


@router.get("/index/settle")
def to_settle() -> dict:
    try:
        with closing(open_index()) as conn:
            return {"items": settle.items(conn)}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/index/settle/{item_id}")
def settle_one(item_id: int, body: Answer) -> dict:
    try:
        with closing(open_index()) as conn:
            settle.answer(conn, item_id, body.answer)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    logger.info("settle: item %d answered", item_id)
    return {"ok": True}
