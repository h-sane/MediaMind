"""Teach who's who: pick clear faces, name them, re-sort the library.

  GET  /v1/libraries/{id}/teach/faces       face tiles to pick examples from
  GET  /v1/libraries/{id}/teach/people      people with example counts (here + other libraries)
  GET  /v1/libraries/{id}/teach/examples-elsewhere?name=   a person's example faces in other libraries
  PUT  /v1/libraries/{id}/teach/people/{person_id}/membership   {membership: member | guest | null}
  POST /v1/libraries/{id}/teach/examples    {face_ids, person_id | name}
  POST /v1/libraries/{id}/teach/examples/remove   {face_ids, not_them, person_id}   (not_them: "that is
                                            not them", remembered so no sort names them so again;
                                            with person_id: No to an open "is this X?")
  POST /v1/libraries/{id}/teach/apply       re-sort against every library's examples
  POST /v1/libraries/{id}/teach/apply-job   the same, as a job with progress
  POST /v1/libraries/{id}/files/forget-missing   drop index rows of files gone from disk

See core/faces/teach.py.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import time
from collections import defaultdict
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel
from fastapi.responses import FileResponse

from mediamind.api.models import (
    TeachApplyOut,
    TeachExamplesIn,
    TeachExamplesRemoveIn,
    TeachFaceOut,
    TeachFacesOut,
    TeachForeignExampleOut,
    TeachMembershipIn,
    TeachPersonOut,
)
from mediamind.core import foreground
from mediamind.core import whos_who_cache as ww
from mediamind.core.faces import corrections, teach
from mediamind.core.faces.in_file import is_background
from mediamind.store import face_writes
from mediamind.store.db import open_library_db, reads_unified
from mediamind.store.strangers import strangers
from mediamind.store.persons import files_per_person, latest_faces_scan

router = APIRouter(tags=["teach"])
logger = logging.getLogger(__name__)

# Someone whose own folder lies outside this folder is a guest here, and someone whose folder lies
# inside it belongs here (teach_people). For people with no folder yet:
# a person in fewer files than 1/GUEST_SHARE of this folder's most-seen person is a guest here
# (someone from another group in a few shared pictures), unless the user says otherwise. Someone
# named here (has examples here) is never a guest by count: just named, nothing is sorted to them yet.
# ponytail: one share for every folder; a folder of one person plus many one-off friends is the
# case the manual switch covers. A folder with nobody named in it (a source folder such as
# Downloads, whose people all live elsewhere) has no guests by count: everyone is listed alike.
GUEST_SHARE = 20


def _library_root(request: Request, library_id: str) -> Path:
    lib = request.app.state.registry.get(library_id)
    if lib is None:
        raise HTTPException(status_code=404, detail="Unknown library")
    return Path(lib.path)


def _provider(conn, require_scan: bool = False) -> str:
    """Sorting needs a scan; looking does not, since a watched folder's faces arrive through the
    watcher, which records no scan."""
    scanned = latest_faces_scan(conn) is not None
    row = conn.execute("SELECT provider_id FROM faces LIMIT 1").fetchone()
    if row is not None and (scanned or not require_scan):
        return row["provider_id"]
    if not scanned:
        raise HTTPException(status_code=409, detail="Scan this folder for people first.")
    raise HTTPException(status_code=409, detail="The last scan found no faces here.")


def _other_library_openers(request: Request, library_id: str):
    for lib in request.app.state.registry.list():
        if lib.id != library_id:
            yield lambda p=Path(lib.path): open_library_db(p)


def _examples_elsewhere(request: Request, library_id: str, provider_id: str):
    """Other folders' named examples, for counting. From the cache once it is filled
    (core/example_cache.py); before that, by reading every folder's index."""
    refresher = getattr(request.app.state, "example_refresher", None)
    if not reads_unified() and (refresher is None or not refresher.ready.is_set()):
        return teach.pool_foreign_examples(_other_library_openers(request, library_id), provider_id)
    from mediamind.core import example_cache
    from mediamind.store import global_people as gp_store

    gp = gp_store.open_global_db()
    try:
        return example_cache.foreign_examples(
            gp, provider_id, library_id, {lib.id for lib in request.app.state.registry.list()})
    finally:
        gp.close()


def _tile(r, root: Path, *, is_example: bool, background: bool) -> TeachFaceOut:
    """A face row (id, file_id, frame_no, w, person_id, name, path, kind) as a tile."""
    path = r["path"].replace("\\", "/")
    # str(root / path) without a Path per tile: a third of a second of a 20,000 tile page.
    return TeachFaceOut(
        face_id=r["id"], file_id=r["file_id"], path=path, abs_path=os.path.join(str(root), path.replace("/", os.sep)),
        kind=r["kind"], frame_no=r["frame_no"], width=r["w"], person_id=r["person_id"],
        person_name=r["name"], is_example=is_example, background=background,
    )


@router.get("/libraries/{library_id}/teach/faces", response_model=TeachFacesOut)
def teach_faces(
    library_id: str,
    request: Request,
    under: str | None = Query(default=None, description="library-relative folder"),
    person_id: int | None = Query(default=None),
    unnamed: bool = Query(default=False, description="only faces not on a named person"),
    include_background: bool = Query(default=False),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=300, ge=1, le=20000),
):
    root = _library_root(request, library_id)
    return ww.answer(library_id, ("faces", under, person_id, unnamed, include_background, offset, limit),
                     lambda: _faces(library_id, root, under, person_id, unnamed, include_background, offset, limit),
                     _FACES_JSON)


_FACES_JSON = ww.model_json(TeachFacesOut)
_PEOPLE_JSON = ww.model_json(list[TeachPersonOut])


def _faces(library_id: str, root: Path, under, person_id, unnamed, include_background, offset, limit) -> TeachFacesOut:
    # This folder's files, their faces and people by key from the whole index's tables (main.):
    # the folder's views of faces and people list its files and people again for each row.
    conn = open_library_db(root)
    try:
        provider_id = _provider(conn)
        rows = conn.execute(
            """
            SELECT f.id, f.file_id, f.frame_no, f.bbox_x2 - f.bbox_x1 AS w, f.person_id,
                   p.name, fi.path, fi.kind
            FROM files fi JOIN main.faces f ON f.file_id = fi.id
            LEFT JOIN main.persons p ON p.id = f.person_id
            WHERE f.provider_id = ?
            ORDER BY f.id
            """,
            (provider_id,),
        ).fetchall()
        example_ids = {e.face_id for e in ww.examples(conn, library_id, provider_id)}
        # A stranger beside someone who is named is a background face of any size. In a file where
        # nobody is named every face stays: it may be the first picture of someone new.
        sorted_files = {r["file_id"] for r in rows if r["name"]}
        passing = strangers(conn, [r["id"] for r in rows if not r["name"] and r["file_id"] in sorted_files])
    finally:
        conn.close()

    frames = defaultdict(list)
    for r in rows:
        frames[(r["file_id"], r["frame_no"])].append(r["w"])
    for ws in frames.values():
        ws.sort(reverse=True)

    prefix = under.strip("/").replace("\\", "/") + "/" if under and under.strip("/") else None
    picked = []  # (not an example, -width, order read, row, background)
    for r in rows:
        ws = frames[(r["file_id"], r["frame_no"])]
        background = is_background(r["w"], ws) or r["id"] in passing
        if prefix and not r["path"].replace("\\", "/").startswith(prefix):
            continue
        if person_id is not None and r["person_id"] != person_id:
            continue
        if unnamed and r["name"]:
            continue
        if background and not include_background and r["id"] not in example_ids:
            continue
        picked.append((r["id"] not in example_ids, -r["w"], len(picked), r, background))
    # Examples first, then biggest (clearest) faces. Only the page sent is turned into tiles.
    picked.sort(key=lambda t: t[:3])
    return TeachFacesOut(total=len(picked), faces=[
        _tile(r, root, is_example=not plain, background=background)
        for plain, _, _, r, background in picked[offset:offset + limit]])


@router.get("/libraries/{library_id}/teach/people", response_model=list[TeachPersonOut])
def teach_people(library_id: str, request: Request):
    root = _library_root(request, library_id)
    return ww.answer(library_id, ("people",), lambda: _people(library_id, request, root), _PEOPLE_JSON)


def _people(library_id: str, request: Request, root: Path) -> list[TeachPersonOut]:
    conn = open_library_db(root)
    try:
        provider_id = _provider(conn)
        here = defaultdict(int)
        for e in ww.examples(conn, library_id, provider_id):
            here[e.person_id] += 1
        persons = [r for r in conn.execute(
            "SELECT id, name, membership FROM persons WHERE provider_id = ? ORDER BY id", (provider_id,))
            if r["name"] is not None or r["id"] in here]
        files_of = files_per_person(conn, [p["id"] for p in persons])
    finally:
        conn.close()
    elsewhere, display = _examples_elsewhere(request, library_id, provider_id)
    from mediamind.core.placement import primary_folders, within
    from mediamind.store import global_people as gp_store

    gp = gp_store.open_global_db()
    try:
        folders = primary_folders(gp)
    finally:
        gp.close()

    # An inbox has nobody who belongs to it, so no guests either (core/folder_role.py).
    from mediamind.core.folder_role import is_inbox

    inbox = is_inbox(request.app.state.registry, library_id)
    top = max((files_of.get(p["id"], 0) for p in persons), default=0)

    def guest(p, folder: str | None) -> bool:
        # The user's word first. Then the person's own folder: inside this folder they belong
        # here (a member's folder in their group's folder), elsewhere they are a guest (a member
        # of another group in a few pictures), however many files they have here. With no
        # folder yet, the count decides.
        if inbox:
            return False
        if p["membership"] is not None:
            return p["membership"] == "guest"
        if folder:
            return not within(folder, str(root))
        return bool(here) and not here.get(p["id"]) and files_of.get(p["id"], 0) * GUEST_SHARE < top

    out, seen = [], set()
    for p in persons:
        key = teach.name_key(p["name"]) if p["name"] else None
        seen.add(key)
        folder = folders.get(key) if key else None
        out.append(TeachPersonOut(
            person_id=p["id"], name=p["name"] or "Unnamed person",
            examples_here=here.get(p["id"], 0),
            examples_elsewhere=len(elsewhere.get(key, [])) if key else 0, files=files_of.get(p["id"], 0),
            guest=guest(p, folder),
            membership=None if inbox else p["membership"], primary_location=folder,
        ))
    for key, embs in elsewhere.items():
        if key not in seen:
            out.append(TeachPersonOut(person_id=None, name=display.get(key, key), examples_here=0,
                                      examples_elsewhere=len(embs), files=0, guest=not inbox))
    out.sort(key=lambda p: p.name.casefold())
    return out


@router.get("/libraries/{library_id}/teach/examples-elsewhere", response_model=list[TeachForeignExampleOut])
def examples_elsewhere(
    library_id: str,
    request: Request,
    name: str = Query(min_length=1),
    limit: int = Query(default=6, ge=1, le=50),
    here: bool = Query(default=False, description="This library's examples too"),
) -> list[TeachForeignExampleOut]:
    """A person's named examples in the other libraries, clearest first: what a guest looks like
    when this folder has none of their examples. Only the libraries (and face models) the global
    example cache lists for the name are read. One that can't be reached is skipped, as its
    pictures couldn't be shown; one with a damaged row is skipped rather than failing the rest."""
    from mediamind.core import example_cache
    from mediamind.core.reachability import is_root_reachable
    from mediamind.store import global_people as gp_store

    key = teach.name_key(name)
    if reads_unified():  # one pass over the index, not every example in it and then each holder
        out, reachable = [], {}
        with foreground.turn():
            held = ww.memo(("examples-of", key), lambda: example_cache.examples_of(key))
        for holder_id, r in sorted(held, key=lambda x: (x[0], x[1]["id"])):
            lib = request.app.state.registry.get(holder_id) if here or holder_id != library_id else None
            if lib is None:
                continue
            if holder_id not in reachable:
                reachable[holder_id] = is_root_reachable(lib.root)
            if reachable[holder_id]:
                out.append(TeachForeignExampleOut(
                    library_id=lib.id, face=_tile(r, lib.root, is_example=True, background=False)))
        out.sort(key=lambda e: -e.face.width)
        return out[:limit]
    gp = gp_store.open_global_db()
    try:
        holders = {(lib, provider) for lib, provider, k, _ in example_cache.rows(gp)
                   if k == key and (here or lib != library_id)}
    finally:
        gp.close()

    out: list[TeachForeignExampleOut] = []
    for holder_id, provider_id in sorted(holders):
        lib = request.app.state.registry.get(holder_id)
        if lib is None or not is_root_reachable(lib.root):
            continue
        try:
            conn = open_library_db(lib.root)
        except Exception:  # LibraryOffline and friends
            continue
        try:
            persons = [r["id"] for r in conn.execute(
                "SELECT id, name FROM persons WHERE name IS NOT NULL AND provider_id = ?", (provider_id,))
                if teach.name_key(r["name"]) == key]
            # Only this person's faces, not the whole library's embeddings.
            rows = conn.execute(
                f"""SELECT f.id, f.file_id, f.frame_no, f.bbox_x2 - f.bbox_x1 AS w, f.person_id, p.name,
                          fi.path, fi.kind, f.embedding, f.bbox_x1, f.bbox_y1, f.bbox_x2, f.bbox_y2, fi.content_hash
                   FROM faces f JOIN files fi ON fi.id = f.file_id JOIN persons p ON p.id = f.person_id
                   WHERE f.provider_id = ? AND f.person_id IN ({",".join("?" * len(persons))})""",
                (provider_id, *persons)).fetchall() if persons else []
            examples = {e.face_id for e in teach.library_examples(conn, provider_id, rows)}
        except (sqlite3.Error, ValueError):
            continue
        finally:
            conn.close()
        out += [TeachForeignExampleOut(library_id=lib.id, face=_tile(r, lib.root, is_example=True, background=False))
                for r in rows if r["id"] in examples]
    out.sort(key=lambda e: -e.face.width)
    return out[:limit]


@router.put("/libraries/{library_id}/teach/people/{person_id}/membership")
def set_membership(library_id: str, person_id: int, body: TeachMembershipIn, request: Request):
    """Say whether a person belongs to this folder or is only a guest in it. Only changes how
    Who's who lists them; sorting and their files are untouched."""
    conn = open_library_db(_library_root(request, library_id))
    try:
        changed = face_writes.set_person_membership(conn, person_id, body.membership)
        conn.commit()
    finally:
        conn.close()
    if changed == 0:
        raise HTTPException(status_code=404, detail="Unknown person")
    return {"person_id": person_id, "membership": body.membership}


@router.post("/libraries/{library_id}/teach/examples")
def add_examples(library_id: str, body: TeachExamplesIn, request: Request):
    if not body.face_ids:
        raise HTTPException(status_code=422, detail="Pick at least one face.")
    conn = open_library_db(_library_root(request, library_id))
    try:
        try:
            pid = corrections.name_faces(request.app.state.registry, library_id, conn, body.face_ids,
                                         person_id=body.person_id, name=body.name)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e))
    finally:
        conn.close()
    return {"person_id": pid, "added": len(body.face_ids)}


@router.post("/libraries/{library_id}/teach/examples/remove")
def remove_examples(library_id: str, body: TeachExamplesRemoveIn, request: Request):
    conn = open_library_db(_library_root(request, library_id))
    try:
        if body.not_them and body.person_id is not None:
            changed = teach.not_this_person(conn, body.face_ids, body.person_id)
        elif body.not_them:
            changed = corrections.not_them(request.app.state.registry, library_id, conn, body.face_ids)
        else:
            teach.remove_examples(conn, body.face_ids)
            changed = body.face_ids
    finally:
        conn.close()
    return {"removed": len(changed), "face_ids": changed}


@router.post("/libraries/{library_id}/teach/apply", response_model=TeachApplyOut)
def apply(library_id: str, request: Request):
    conn = open_library_db(_library_root(request, library_id))
    try:
        return teach.apply_in_registry(request.app.state.registry, library_id, conn, _provider(conn, require_scan=True),
                                       refresher=getattr(request.app.state, "example_refresher", None))
    finally:
        conn.close()


@router.post("/libraries/{library_id}/teach/apply-job", status_code=202)
def start_apply(library_id: str, request: Request):
    """The same sort as a job: which folder's examples are being read, then sorting. The
    result is the TeachApplyOut dict."""
    from mediamind.api.routes.organize import _snapshot

    root = _library_root(request, library_id)
    registry = request.app.state.registry
    refresher = getattr(request.app.state, "example_refresher", None)
    conn = open_library_db(root)
    try:
        provider = _provider(conn, require_scan=True)  # "scan first" answers the click, not the job
    finally:
        conn.close()

    def runner(ctx) -> dict:
        conn = open_library_db(root)
        try:
            return teach.apply_in_registry(registry, library_id, conn, provider,
                                           lambda d, t, phase, what: ctx.report_progress(d, t, phase, what),
                                           refresher=refresher)
        finally:
            conn.close()

    return _snapshot(request.app.state.job_manager.start(library_id, "teach-sort", runner))


@router.get("/libraries/{library_id}/teach/faces/{face_id}/frame")
def face_frame(
    library_id: str,
    face_id: int,
    request: Request,
    size: int = Query(default=1600, ge=256, le=4096),
):
    """The whole photo (or the sampled video frame) a face came from, with that face
    outlined — the yes/no review needs the real picture, not a small crop. Disk-cached
    beside the face crops, keyed like them, so it still shows while the drive is offline."""
    from mediamind.api.routes.persons import _THUMB_CACHE_HEADERS
    from mediamind.core import face_pictures
    from mediamind.store.persons import get_face

    start = time.perf_counter()
    root = _library_root(request, library_id)
    conn = open_library_db(root)
    try:
        info = get_face(conn, face_id)
    finally:
        conn.close()
    if info is None:
        raise HTTPException(status_code=404, detail="Unknown face id")
    looked_up = locked = time.perf_counter()

    cache_path = face_pictures.frame_path(library_id, info.path, info.frame_no, info.bbox, size)
    if not cache_path.exists():
        abs_path = root / info.path
        with face_pictures.file_lock(abs_path):  # one decode of a file at a time (core/face_pictures.py)
            locked = time.perf_counter()
            if not cache_path.exists():
                if not abs_path.exists():
                    raise HTTPException(status_code=409, detail="The file isn't reachable right now. Is its drive connected?")
                frame = face_pictures.decode(abs_path, info.kind, info.frame_no)
                if frame is None:
                    raise HTTPException(status_code=422, detail="This file couldn't be decoded.")
                data = face_pictures.frame_jpeg(frame, info.bbox, size)
                if data is None:
                    raise HTTPException(status_code=422, detail="This file couldn't be decoded.")
                face_pictures.keep(cache_path, data)
    end = time.perf_counter()
    if end - start >= 1.0:  # against the "slow request" line, the rest is the wait for a thread
        logger.info("slow picture: face %d index %.2f s, file lock %.2f s, decode %.2f s",
                    face_id, looked_up - start, locked - looked_up, end - locked)
    return FileResponse(cache_path, media_type="image/jpeg", headers=_THUMB_CACHE_HEADERS)


class ForgetMissingIn(BaseModel):
    paths: list[str] | None = None  # absolute


@router.post("/libraries/{library_id}/files/forget-missing")
def forget_missing_files(library_id: str, request: Request, body: ForgetMissingIn | None = None) -> dict:
    """Drop index rows (and their faces and review questions) of files that are gone from
    disk, so no screen offers a deleted file. With `paths` only those are looked at, which is what
    a delete or a move asks for. Never touches a file; see store/missing_files.py."""
    from mediamind.store.missing_files import forget_missing

    root = _library_root(request, library_id)
    conn = open_library_db(root)
    try:
        removed = forget_missing(conn, root, body.paths if body else None)
        if removed:
            ww.forget()  # a deleted file is never shown again, not even once
        return {"removed": removed}
    finally:
        conn.close()
