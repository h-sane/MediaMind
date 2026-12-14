"""Ignored files: "Ignore this file" in Who's who, and the "Ignored files" tab.

  GET  /v1/libraries/{id}/teach/ignored?under=     the ignored files, with where they are on disk
  POST /v1/libraries/{id}/teach/ignored            {paths} ignore them: their faces count for nothing
  POST /v1/libraries/{id}/teach/ignored/restore    {paths} stop ignoring them: their faces come back

Moving them is the app's usual move (fs-ops); they stay ignored wherever they land. See
store/ignored_files.py.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from mediamind.store import ignored_files as store
from mediamind.store.db import open_library_db

router = APIRouter(tags=["ignored-files"])


class PathsIn(BaseModel):
    paths: list[str]  # library-relative


def _root(request: Request, library_id: str) -> Path:
    lib = request.app.state.registry.get(library_id)
    if lib is None:
        raise HTTPException(status_code=404, detail="Unknown library")
    return Path(lib.path)


def _people_changed() -> None:
    from mediamind.api.routes.global_people import _invalidate_cache
    from mediamind.core import people_hub

    _invalidate_cache()
    people_hub.forget()


@router.get("/libraries/{library_id}/teach/ignored")
def list_ignored(library_id: str, request: Request, under: str | None = Query(default=None)):
    root = _root(request, library_id)
    conn = open_library_db(root)
    try:
        files = store.ignored_files(conn, under)
    finally:
        conn.close()
    return [{**f, "abs_path": str(root / f["path"])} for f in files]


@router.post("/libraries/{library_id}/teach/ignored")
def ignore(library_id: str, body: PathsIn, request: Request):
    """Ignore whole files: every face in them leaves people, the sort, Suggestions and the
    questions, now and after any rescan. Nothing on disk changes."""
    conn = open_library_db(_root(request, library_id))
    try:
        done = store.ignore(conn, body.paths)
    finally:
        conn.close()
    if body.paths and not done:
        raise HTTPException(status_code=404, detail=f"{Path(body.paths[0]).name} isn't in this folder's index yet.")
    _people_changed()
    return {"ignored": done}


@router.post("/libraries/{library_id}/teach/ignored/restore")
def restore(library_id: str, body: PathsIn, request: Request):
    """Stop ignoring files: their faces come back with the names they had."""
    root = _root(request, library_id)
    conn = open_library_db(root)
    try:
        done = store.restore(conn, root, body.paths)
    finally:
        conn.close()
    _people_changed()
    return {"restored": done}
