"""Incremental duplicate-flag routes: list, dismiss, remove (Performance & Ingest
V4 Phase 3). Registered in api/app.py."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from mediamind.api.routes.inbox import _why_not_removable
from mediamind.config import fs_ops_dir
from mediamind.core import safety
from mediamind.core.libraries import LibraryRegistry
from mediamind.store.db import open_library_db
from mediamind.store.duplicate_flags import dismiss_flag, list_flags

router = APIRouter(tags=["duplicate-flags"])
logger = logging.getLogger("mediamind.duplicate_flags")


class DuplicateFlagOut(BaseModel):
    id: int
    path: str
    match_path: str
    match_type: str
    flagged_at: float


def _registry(request: Request) -> LibraryRegistry:
    return request.app.state.registry


def _get_library_root(request: Request, library_id: str) -> Path:
    lib = _registry(request).get(library_id)
    if lib is None:
        raise HTTPException(status_code=404, detail="Unknown library")
    return Path(lib.path)


def _open_library_db(library_root: Path):
    return open_library_db(library_root)


@router.get("/libraries/{library_id}/duplicate-flags", response_model=list[DuplicateFlagOut])
def list_duplicate_flags(library_id: str, request: Request):
    library_root = _get_library_root(request, library_id)
    conn = _open_library_db(library_root)
    try:
        flags = list_flags(conn, library_root)
    finally:
        conn.close()
    return [
        DuplicateFlagOut(
            id=f.id, path=f.path, match_path=f.match_path, match_type=f.match_type, flagged_at=f.flagged_at
        )
        for f in flags
    ]


@router.post("/libraries/{library_id}/duplicate-flags/{flag_id}/dismiss")
def dismiss_duplicate_flag(library_id: str, flag_id: int, request: Request):
    library_root = _get_library_root(request, library_id)
    conn = _open_library_db(library_root)
    try:
        ok = dismiss_flag(conn, flag_id)
    finally:
        conn.close()
    if not ok:
        raise HTTPException(status_code=404, detail="Unknown duplicate flag")
    return {"status": "dismissed"}


@router.post("/libraries/{library_id}/duplicate-flags/{flag_id}/remove")
def remove_duplicate_flag(library_id: str, flag_id: int, request: Request, both: bool = False,
                          permanent: bool = False, side: str | None = None):
    """Send one file of the pair to the Recycle Bin and keep the other, or both, only while the two
    are still what the check saw; otherwise nothing is removed (409). `side`: "new" the flagged
    file, "there" the one it matched, "both" the two of them. Without it, `both` decides (the
    app's older call)."""
    side = side or ("both" if both else "new")
    if side not in ("new", "there", "both"):
        raise HTTPException(status_code=422, detail="side must be new, there or both")
    library_root = _get_library_root(request, library_id)
    conn = _open_library_db(library_root)
    try:
        flag = next((f for f in list_flags(conn, library_root) if f.id == flag_id), None)
        if flag is None:
            raise HTTPException(status_code=404, detail="These files are no longer both there. Nothing was removed.")
        path, other = library_root / flag.path, library_root / flag.match_path
        row = {"path": str(path), "other_path": str(other), "content_hash": flag.content_hash,
               "size": None, "kind": flag.match_type}
        problem = _why_not_removable(row, side)
        if problem:
            logger.warning("duplicate flag %s not removed: %s", flag_id, problem)
            raise HTTPException(status_code=409, detail=f"{problem} Nothing was removed.")
        targets = {"new": [path], "there": [other], "both": [path, other]}[side]
        if not permanent and not all(safety.recycle_bin_supported(t) for t in targets):
            raise HTTPException(status_code=409, detail="This drive has no Recycle Bin. Nothing was removed.")
        report = safety.trash(targets, permanent=permanent,
                              manifest_path=safety.new_manifest_path(fs_ops_dir(), "duplicate-flag-remove"))
        if report.errors:
            raise HTTPException(status_code=409, detail=report.errors[0].error or "Could not remove it.")
        dismiss_flag(conn, flag_id)
    finally:
        conn.close()
    return {"status": "ok"}
