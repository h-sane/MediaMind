"""The People page (docs/PEOPLE_TAB_V3_DESIGN.md): everyone, a person's files, several people's
files, the Folders view, tags and the zip export. Every answer comes from the snapshot in
`core/people_hub.py`, so none of them reads the drive or makes a pass over the index."""

from __future__ import annotations

import logging
from contextlib import closing

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from mediamind.core import people_export, people_files, people_hub
from mediamind.store import unified_overview
from mediamind.api.routes.people_view import _layout

logger = logging.getLogger("mediamind.api.people_hub")
router = APIRouter(tags=["people-view"], prefix="/people-view")

NOT_ONE_INDEX = {"ready": False, "reason": "The People page needs the one index. Open MediaMind once to switch."}


class PeopleFilesIn(BaseModel):
    people: list[str]
    part: str = "all"  # one person: all, home (their own folder) or elsewhere
    together: bool = False  # several people: only files with all of them


class PeopleTagsIn(BaseModel):
    tags: list[str]


class PeopleExportIn(PeopleFilesIn):
    to: str  # the zip to write


def _snap(request: Request):
    try:
        return people_hub.snapshot(request.app.state.registry, _layout(request))
    except people_hub.NotOneIndex:
        return None


def _rows(snap, ids: list[int]) -> dict:
    with closing(unified_overview.app_wide()) as conn:
        return people_files.rows(conn, ids, snap.roots)


def _files(snap, body: PeopleFilesIn) -> list[int]:
    if body.part not in people_hub.PARTS:
        raise HTTPException(status_code=422, detail="part is all, home or elsewhere.")
    unknown = [i for i in body.people if i not in snap.people]
    if unknown:
        raise HTTPException(status_code=404, detail="That person is not here any more. Refresh the page.")
    return people_hub.files_of(snap, body.people, body.part, body.together)


@router.get("/hub")
def hub(request: Request):
    """Everyone, the same-person questions, the tag chips, pins and collections."""
    snap = _snap(request)
    if snap is None:
        return NOT_ONE_INDEX
    return Response(people_hub.hub_json(snap), media_type="application/json")


@router.post("/files")
def files(body: PeopleFilesIn, request: Request):
    """The files of one person (all of them, those in their own folder, or those elsewhere), or of
    several people (any of them, or only pictures with all of them), newest first."""
    snap = _snap(request)
    if snap is None:
        return NOT_ONE_INDEX
    if not body.people:
        raise HTTPException(status_code=422, detail="Pick at least one person.")
    return JSONResponse({"ready": True, **_rows(snap, _files(snap, body))})


@router.get("/folders")
def folders(request: Request, path: str = Query(default="")):
    """One level of the Folders view; no path is the top: every folder MediaMind looks after."""
    snap = _snap(request)
    if snap is None:
        return NOT_ONE_INDEX
    level = people_hub.folder_out(snap, path or None)
    if not level["found"]:
        raise HTTPException(status_code=404, detail="That folder is not in MediaMind's index.")
    ids = level.pop("file_ids")
    return JSONResponse({"ready": True, **level, **_rows(snap, ids)})


@router.get("/folder-files")
def folder_files(request: Request, path: str = Query(...)):
    """Every file in a folder and below it, for Show everyone's files."""
    snap = _snap(request)
    if snap is None:
        return NOT_ONE_INDEX
    key = snap.tree.locate(path)
    if key is None:
        raise HTTPException(status_code=404, detail="That folder is not in MediaMind's index.")
    return JSONResponse({"ready": True, **_rows(snap, snap.tree.under(key))})


@router.put("/people-tags")
def set_tags(request: Request, body: PeopleTagsIn, person: str = Query(...)):
    """Replace one person's tags (family, friend, a group's name...)."""
    snap = _snap(request)
    if snap is None:
        return NOT_ONE_INDEX
    p = snap.people.get(person)
    if p is None:
        raise HTTPException(status_code=404, detail="That person is not here any more. Refresh the page.")
    kept = _layout(request).set_tags(p.tag_key, body.tags, [k for k in p.tag_keys if k != p.tag_key])
    people_hub.retag(snap, person, kept)  # in place: a tag is no reason to read the whole index again
    return {"ok": True, "tags": kept}


@router.post("/export", status_code=202)
def export(body: PeopleExportIn, request: Request):
    """Zip these files into `to`, as a job. Reads the originals only."""
    from mediamind.api.routes.organize import _snapshot

    snap = _snap(request)
    if snap is None:
        raise HTTPException(status_code=409, detail=NOT_ONE_INDEX["reason"])
    if not body.people:
        raise HTTPException(status_code=422, detail="Pick at least one person.")
    ids = _files(snap, body)
    if not ids:
        raise HTTPException(status_code=422, detail="There are no files to export.")
    try:
        dest = people_export.check_destination(body.to)
    except people_export.ExportError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    with closing(unified_overview.app_wide()) as conn:
        paths = people_files.paths(conn, ids)
    logger.info("Export of %d files for %d people asked", len(paths), len(body.people))
    job = request.app.state.job_manager.start("", "people-export", lambda ctx: people_export.write_zip(paths, dest, ctx))
    return _snapshot(job)
