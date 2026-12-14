"""It's someone else: who else a face in Who's who could be (core/faces/pick.py).

  GET /v1/libraries/{id}/teach/names                 every named person, with the folder they belong to
  GET /v1/libraries/{id}/teach/closest?face_id=&limit=   the named people a face looks most like

`closest` leaves out the person the face's question asks about, anyone already said No to for
this face, and anyone already named in the same picture (one person per picture). The CLI's
`mediamind faces names|closest` calls `names_for` and `closest_for` directly.

  GET /v1/libraries/{id}/teach/faces/{face_id}/in-file   every distinct face of that face's file
  GET /v1/faces/in-file?path=                            the same, for a file known only by its path
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

import numpy as np
from fastapi import APIRouter, HTTPException, Query, Request

from mediamind.api.models import TeachNameOut
from mediamind.api.routes.teach import _provider
from mediamind.core import example_cache
from mediamind.core.faces import pick, teach
from mediamind.core.faces.in_file import faces_in_file, faces_of_path
from mediamind.store import global_people as gp_store
from mediamind.store import rejected_matches
from mediamind.store.db import open_library_db

logger = logging.getLogger(__name__)

router = APIRouter(tags=["teach"])


def _local_ids(conn, provider_id: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in conn.execute("SELECT id, name FROM persons WHERE name IS NOT NULL AND provider_id = ? ORDER BY id",
                          (provider_id,)):
        out.setdefault(teach.name_key(r["name"]), r["id"])
    return out


def names_for(registry, lib) -> list[TeachNameOut]:
    conn = open_library_db(Path(lib.path))
    try:
        local = _local_ids(conn, _provider(conn))
    finally:
        conn.close()
    libs = {l.id: l for l in registry.list()}
    inboxes = {i for i, l in libs.items() if getattr(l, "role", None) == "inbox"}
    gp = gp_store.open_global_db()
    try:
        # A list to pick from: one naming behind is fine, waiting for it on every click is not.
        people = pick.everyone(gp, set(libs), inboxes, fresh=False)
    finally:
        gp.close()
    return [TeachNameOut(person_id=local.get(p.key), name=p.name,
                         group=libs[p.group_library_id].name if p.group_library_id else None)
            for p in people]


def closest_for(registry, lib, face_id: int, limit: int) -> list[TeachNameOut] | None:
    """None when the face isn't in this library."""
    started = time.monotonic()
    conn = open_library_db(Path(lib.path))
    try:
        face = conn.execute(
            """SELECT f.provider_id, f.embedding, f.file_id, f.frame_no,
                      f.bbox_x1, f.bbox_y1, f.bbox_x2, f.bbox_y2, fi.content_hash
               FROM faces f JOIN files fi ON fi.id = f.file_id WHERE f.id = ?""", (face_id,)).fetchone()
        if face is None:
            return None
        provider_id = face["provider_id"]
        local = _local_ids(conn, provider_id)
        by_id = {pid: key for key, pid in local.items()}
        # The open question and every earlier answer about this face.
        left_out = {r["person_id"] for r in conn.execute("SELECT person_id FROM pending_matches WHERE face_id = ?",
                                                         (face_id,))}
        said_no = rejected_matches.load_for(conn, provider_id, [face["content_hash"]])
        bbox = (face["bbox_x1"], face["bbox_y1"], face["bbox_x2"], face["bbox_y2"])
        left_out |= {pid for pid in by_id if rejected_matches.is_rejected(
            said_no, face["content_hash"], bbox, pid, face["frame_no"])}
        left_out |= {r["person_id"] for r in conn.execute(
            "SELECT person_id FROM faces WHERE file_id = ? AND frame_no = ? AND id != ? AND person_id IS NOT NULL",
            (face["file_id"], face["frame_no"], face_id))}
    finally:
        conn.close()

    gp = gp_store.open_global_db()
    try:
        # This folder's examples too: the cache holds every folder's, refreshed after each change.
        # A hint: the people as of the last read, read again in the background after a change.
        pool, display = example_cache.foreign_examples(gp, provider_id, "", {l.id for l in registry.list()},
                                                        fresh=False)
    finally:
        gp.close()
    exclude = {by_id[pid] for pid in left_out if pid in by_id}
    ranked = pick.closest(np.frombuffer(face["embedding"], dtype=np.float32), pool, exclude, limit)
    logger.info("closest people for face %d: %d of %d named, %.0f ms",
                face_id, len(ranked), len(pool), (time.monotonic() - started) * 1000)
    return [TeachNameOut(person_id=local.get(key), name=display.get(key, key)) for key, _ in ranked]


def _lib(request: Request, library_id: str):
    lib = request.app.state.registry.get(library_id)
    if lib is None:
        raise HTTPException(status_code=404, detail="Unknown library")
    return lib


@router.get("/libraries/{library_id}/teach/names", response_model=list[TeachNameOut])
def names(library_id: str, request: Request) -> list[TeachNameOut]:
    return names_for(request.app.state.registry, _lib(request, library_id))


@router.get("/libraries/{library_id}/teach/closest", response_model=list[TeachNameOut])
def closest(
    library_id: str,
    request: Request,
    face_id: int = Query(),
    limit: int = Query(default=5, ge=1, le=20),
) -> list[TeachNameOut]:
    out = closest_for(request.app.state.registry, _lib(request, library_id), face_id, limit)
    if out is None:
        raise HTTPException(status_code=404, detail="Unknown face")
    return out


@router.get("/faces/in-file")
def in_file_by_path(request: Request, path: str) -> dict:
    # A file with no faces on record is an empty list, not an error.
    return faces_of_path(request.app.state.registry.list(), path) or {"library_id": None, "kind": "image", "faces": []}


@router.get("/libraries/{library_id}/teach/faces/{face_id}/in-file")
def in_file(library_id: str, face_id: int, request: Request) -> dict:
    conn = open_library_db(Path(_lib(request, library_id).path))
    try:
        out = faces_in_file(conn, face_id)
    finally:
        conn.close()
    if out is None:
        raise HTTPException(status_code=404, detail="Unknown face")
    return out
