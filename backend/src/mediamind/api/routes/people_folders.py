"""People folders: counts, primary folders, moving a person's files, group pictures, auto-filing.

  GET  /v1/libraries/{id}/teach/stats?under=                 {total, sorted, unsorted, no_faces, here}
  GET  /v1/libraries/{id}/teach/no-faces?under=              the files behind no_faces
  POST /v1/libraries/{id}/teach/no-faces/answer              {paths, person?} keep them, or add them to them
  POST /v1/libraries/{id}/teach/no-faces/moved               {destinations} where moved ones landed
  GET  /v1/libraries/{id}/teach/no-faces/folders            {name, path} people's folders inside it
  PUT  /v1/libraries/{id}/teach/people/{pid}/primary-location  {path | null, create?}
  GET  /v1/libraries/{id}/teach/people/{pid}/move-plan       what "Move files" would do
  POST /v1/libraries/{id}/teach/people/{pid}/move-plan       the same, as a job with progress
  POST /v1/libraries/{id}/teach/people/{pid}/move            {expected_plan_hash} -> job
  GET  /v1/libraries/{id}/teach/groups                       group pictures waiting for a choice
  GET  /v1/libraries/{id}/teach/groups/{file_id}/folders     {folders} already where it could go
  POST /v1/libraries/{id}/teach/groups/place                 answer one (and maybe remember it)
  GET  /v1/auto-file                                         {library_ids} opted in
  GET  /v1/libraries/{id}/auto-file                          {enabled}
  PUT  /v1/libraries/{id}/auto-file                          {enabled}

See core/placement.py and docs/PEOPLE_FOLDERS_AUTOFILE_PLAN.md.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from mediamind.core import folder_role, move_copies, placement
from mediamind.core import whos_who_cache as ww
from mediamind.core.organize_plan import safe_folder_name
from mediamind.core.reachability import is_root_reachable, same_drive_name
from mediamind.store import global_people as gp_store
from mediamind.store.db import open_library_db
from mediamind.store.unprocessed import tag_file

router = APIRouter(tags=["people-folders"])


class PrimaryLocationIn(BaseModel):
    path: str | None = None
    create: bool = False  # make the folder first (its parent must exist); an existing one is used as it is


class MoveIn(BaseModel):
    expected_plan_hash: str


class PlaceIn(BaseModel):
    file_id: int
    choice: Literal["person", "new", "existing", "stay"]
    person: str | None = None       # name, for "person"
    folder_name: str | None = None  # for "new"
    folder_path: str | None = None  # for "existing": a folder that is already there
    remember: bool = False          # also for every picture of exactly these people: only when ticked


class NoFaceAnswerIn(BaseModel):
    paths: list[str]                # library-relative
    person: str | None = None       # a name: add them to them; None: keep them where they are


class NoFaceMovedIn(BaseModel):
    destinations: list[str]         # absolute, where each file landed


class AutoFileIn(BaseModel):
    enabled: bool


def _library(request: Request, library_id: str):
    lib = request.app.state.registry.get(library_id)
    if lib is None:
        raise HTTPException(status_code=404, detail="Unknown library")
    return lib


def _person(request: Request, library_id: str, person_id: int) -> tuple[str, str]:
    conn = open_library_db(Path(_library(request, library_id).path))
    try:
        row = conn.execute("SELECT name, provider_id FROM persons WHERE id = ?", (person_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        raise HTTPException(status_code=404, detail="Unknown person")
    if not row["name"]:
        raise HTTPException(status_code=422, detail="Name this person first.")
    return row["name"], row["provider_id"]


def _moving(ctx, moves: list[placement.Placement]):
    """Progress for execute_moves: the count, and the name of the file being moved next."""
    def report(done: int, total: int) -> None:
        ctx.report_progress(done, total, "moving", Path(moves[min(done, len(moves) - 1)].file.path).name)
    return report


def _invalidate_people_cache() -> None:
    from mediamind.api.routes.global_people import _invalidate_cache

    _invalidate_cache()


@router.get("/libraries/{library_id}/teach/stats")
def stats(library_id: str, request: Request, under: str | None = Query(default=None)):
    """The counts for the folder on screen (sub-folders included), and `here`: the files lying in
    the folder itself and why each is still there (placement.here_breakdown)."""
    lib = _library(request, library_id)
    return ww.answer(library_id, ("stats", under), lambda: _stats(lib, library_id, under), ww.plain_json)


def _stats(lib, library_id: str, under: str | None) -> dict:
    root = Path(lib.path)
    conn = open_library_db(root)
    gp = gp_store.open_global_db()
    try:
        return placement.file_stats(conn, under) | {"here": placement.here_breakdown(
            gp, conn, library_id, root, under, inbox=lib.role == folder_role.INBOX)}
    finally:
        gp.close()
        conn.close()


@router.get("/libraries/{library_id}/teach/no-faces")
def no_faces(library_id: str, request: Request, under: str | None = Query(default=None)):
    """The pictures and videos with no face found, to look at and keep, move or delete."""
    root = Path(_library(request, library_id).path)
    return ww.answer(library_id, ("no-faces", under), lambda: _no_faces(root, under), ww.plain_json)


def _no_faces(root: Path, under: str | None) -> list[dict]:
    conn = open_library_db(root)
    try:
        files = placement.no_face_files(conn, under)
        local = _local_names(conn)
    finally:
        conn.close()
    folders = _folders_here(root, local)
    resolved = same_drive_name(root)
    out = []
    for f in files:
        owner = placement.folder_owner(folders, resolved / f["path"]) if folders else None
        out.append({**f, "abs_path": str(root / f["path"]), "folder_person": local[owner][1] if owner else None})
    return out


def _local_names(conn) -> dict[str, tuple[int, str]]:
    """name key -> (this library's person id, name), for every named person."""
    out: dict[str, tuple[int, str]] = {}
    for r in conn.execute("SELECT id, name FROM persons WHERE name IS NOT NULL ORDER BY id"):
        out.setdefault(placement.name_key(r["name"]), (r["id"], r["name"]))
    return out


def _folders_here(root: Path, local: dict[str, tuple[int, str]]) -> dict[str, str]:
    """name key -> primary folder, for the people of this library whose folder is inside it. Only
    a name this library knows, since a file's label is kept on this library's person. Resolved,
    as some folders were saved with the vault's drive letter and the library with its network name."""
    gp = gp_store.open_global_db()
    try:
        primaries = placement.primary_folders(gp)
    finally:
        gp.close()
    resolved = same_drive_name(root)
    out: dict[str, str] = {}
    for key in local:
        if key in primaries:
            folder = same_drive_name(Path(primaries[key]))
            if folder != resolved and folder.is_relative_to(resolved):
                out[key] = str(folder)
    return out


@router.post("/libraries/{library_id}/teach/no-faces/answer")
def answer_no_face(library_id: str, body: NoFaceAnswerIn, request: Request):
    """Keep files with no face where they are, or add them to a person (they then show in their
    pictures). Either way "No faces found" stops asking about them. Nothing on disk changes."""
    conn = open_library_db(Path(_library(request, library_id).path))
    try:
        known = {r["path"] for r in conn.execute("SELECT path FROM files")}
        missing = [p for p in body.paths if p not in known]
        if missing:
            raise HTTPException(status_code=404, detail=f"{Path(missing[0]).name} isn't in this folder's index any more.")
        person = None
        if body.person is not None:
            person = _local_names(conn).get(placement.name_key(body.person))
            if person is None:
                raise HTTPException(status_code=404, detail=f"Nobody here is named {body.person}.")
        for path in body.paths:
            if person is None:
                placement.keep_no_face(conn, path)
            else:
                tag_file(conn, path, person[0])
    finally:
        conn.close()
    if person is not None:
        _invalidate_people_cache()
    return {"ok": True, "answered": len(body.paths)}


@router.get("/libraries/{library_id}/teach/no-faces/folders")
def no_faces_folders(library_id: str, request: Request):
    """The people's folders inside this library, so a file can go into one with one click."""
    root = Path(_library(request, library_id).path)

    def folders_here() -> list[dict]:
        conn = open_library_db(root)
        try:
            local = _local_names(conn)
        finally:
            conn.close()
        return [{"name": local[k][1], "path": p} for k, p in _folders_here(root, local).items()]

    # Kept until the index changes; whether each folder is still on disk is asked every time.
    folders = [f for f in ww.memo(("no-face-folders", library_id), folders_here) if is_root_reachable(Path(f["path"]))]
    return sorted(folders, key=lambda f: f["name"].casefold())


@router.post("/libraries/{library_id}/teach/no-faces/moved")
def no_faces_moved(library_id: str, body: NoFaceMovedIn, request: Request):
    """The user moved files with no face out of the list: where they landed answers them, so the
    watcher indexing them there doesn't ask again. In someone's folder they are added to that
    person; anywhere else in this library they are kept. Works before the watcher has seen them."""
    root = Path(_library(request, library_id).path)
    resolved = same_drive_name(root)
    conn = open_library_db(root)
    try:
        local = _local_names(conn)
        folders = _folders_here(root, local)
        added = False
        for dest in body.destinations:
            target = same_drive_name(Path(dest))
            try:
                rel = target.relative_to(resolved).as_posix()
            except ValueError:
                continue  # another library: its own list asks, if anyone's
            owner = placement.folder_owner(folders, target)
            if owner:
                tag_file(conn, rel, local[owner][0])
                added = True
            else:
                placement.keep_no_face(conn, rel)
    finally:
        conn.close()
    if added:
        _invalidate_people_cache()
    return {"ok": True}


@router.put("/libraries/{library_id}/teach/people/{person_id}/primary-location")
def set_primary_location(library_id: str, person_id: int, body: PrimaryLocationIn, request: Request):
    """The person's physical folder, for everyone of that name in every folder. Moves nothing."""
    name, provider_id = _person(request, library_id, person_id)
    if body.create:
        if not body.path:
            raise HTTPException(status_code=422, detail="Say where to make the folder.")
        try:
            placement.make_person_folder(Path(body.path))
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e))
    gp = gp_store.open_global_db()
    try:
        path = placement.set_primary_folder(gp, library_id, person_id, name, provider_id, body.path)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    finally:
        gp.close()
    _invalidate_people_cache()
    return {"ok": True, "primary_location": path}


def _question_out(q: placement.GroupQuestion, shared: dict[str, list[str]] | None = None) -> dict:
    f = q.file
    parent = str(q.new_folder_parent)
    return {
        "library_id": f.library_id, "file_id": f.file_id, "path": f.path, "abs_path": str(f.abs_path), "kind": f.kind,
        "people": sorted(f.names.values(), key=str.casefold),
        "folders": [{"name": f.names[k], "path": p} for k, p in sorted(q.primaries.items())],
        "new_folder_parent": parent,
        # Folders the pictured people's groups keep such pictures in, nearest group first.
        "shared": [{"path": path, "group": Path(group).name}
                   for path, group in placement.shared_for(list(q.primaries.values()), shared or {})],
        # Listing them can take a minute on a NAS: GET .../teach/groups/{file_id}/folders, for the picture on screen.
        "existing_folders": None,
    }


def _plan(registry, lib, name: str, ctx=None) -> tuple[list[placement.Placement], list[placement.Placement], dict]:
    """Every picture and video of this person in this folder that isn't in their folder yet,
    minus those whose identical copy is already there. Group pictures without a rule are counted
    but not moved: they wait for a choice. With a job `ctx`, each step reports progress."""
    gp = gp_store.open_global_db()
    try:
        primary = placement.primary_folders(gp).get(placement.name_key(name))
        if not primary:
            raise ValueError("Choose this person's folder first.")
        conn = open_library_db(Path(lib.path))
        try:
            if ctx is not None:
                ctx.report_progress(0, 0, "checking", lib.name)
            moves, questions = placement.inbox_plan(gp, conn, lib.id, Path(lib.path), name)
            # A guest's file leaves a people folder only once the user confirmed it (folder_inbox).
            if lib.role != folder_role.INBOX:
                moves, _ = placement.waiting_confirm(moves, Path(lib.path), placement.confirmed_moves(gp, conn))
        finally:
            conn.close()
    finally:
        gp.close()
    moves, there = move_copies.split(
        moves, (lambda d, t, what: ctx.report_progress(d, t, "comparing", what)) if ctx else None)
    return moves, there, {
        "name": name, "primary_location": primary, "moves": len(moves),
        "to_group_folders": sum(1 for m in moves if m.dest != primary),
        "groups_waiting": len(questions), "already_there": len(there), "plan_hash": placement.plan_hash(moves),
        "already_there_files": placement.copies_out(there),
    }


@router.get("/libraries/{library_id}/teach/people/{person_id}/move-plan")
def move_plan(library_id: str, person_id: int, request: Request):
    """What "Move files" would do (see _plan). Blocks; the app uses the job below."""
    name, _ = _person(request, library_id, person_id)
    try:
        return _plan(request.app.state.registry, _library(request, library_id), name)[2]
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.post("/libraries/{library_id}/teach/people/{person_id}/move-plan", status_code=202)
def start_move_plan(library_id: str, person_id: int, request: Request):
    """The same plan as a job, so the app can show which folder is being checked; the plan is
    the job's result. Reading every scanned folder can take a minute on a network drive."""
    from mediamind.api.routes.organize import _snapshot

    name, _ = _person(request, library_id, person_id)
    registry, lib = request.app.state.registry, _library(request, library_id)
    job = request.app.state.job_manager.start(library_id, "people-move-plan", lambda ctx: _plan(registry, lib, name, ctx)[2], person=name)
    return _snapshot(job)


@router.post("/libraries/{library_id}/teach/people/{person_id}/move", status_code=202)
def move_person_files(library_id: str, person_id: int, body: MoveIn, request: Request):
    from mediamind.api.routes.organize import _snapshot

    name, _ = _person(request, library_id, person_id)
    registry, jm = request.app.state.registry, request.app.state.job_manager
    lib = _library(request, library_id)
    running = jm.blocking_for(library_id)
    if running:
        raise HTTPException(status_code=409, detail=f"A {running.type} job is still running here. Try again when it's done.")

    def runner(ctx) -> dict:
        moves, there, summary = _plan(registry, lib, name, ctx)
        if placement.plan_hash(moves) != body.expected_plan_hash:
            raise ValueError("The files changed since you looked. Open Move files again.")
        copies = {"already_there_files": summary["already_there_files"], "to_duplicates": move_copies.send(registry, there)}
        if not moves:
            return {"planned": 0, "moved": 0, "errors": []} | copies
        gp = gp_store.open_global_db()
        try:
            return placement.execute_moves(
                gp, registry, moves, label=f"move-{placement.name_key(name)}",
                on_progress=_moving(ctx, moves), should_cancel=ctx.cancelled) | copies
        finally:
            gp.close()

    job = jm.start(library_id, "people-move", runner, person=name)
    _invalidate_people_cache()
    return _snapshot(job)


@router.get("/libraries/{library_id}/teach/groups")
def group_pictures(library_id: str, request: Request):
    lib = _library(request, library_id)
    return ww.answer(library_id, ("groups",), lambda: _group_pictures(lib, library_id), ww.plain_json)


def _group_pictures(lib, library_id: str) -> list[dict]:
    conn = open_library_db(Path(lib.path))
    gp = gp_store.open_global_db()
    try:
        shared = placement.group_folders(gp)
        return [_question_out(q, shared) for q in placement.library_questions(gp, conn, library_id, Path(lib.path))]
    finally:
        gp.close()
        conn.close()


@router.get("/libraries/{library_id}/teach/groups/{file_id}/folders")
def group_folders(library_id: str, file_id: int, request: Request):
    """Folders already where a group picture could go (an OT4 made earlier), for the picture on
    screen: they are read from the disk, which can take seconds on a NAS."""
    lib = _library(request, library_id)
    conn = open_library_db(Path(lib.path))
    gp = gp_store.open_global_db()
    try:
        q = next((q for q in placement.library_questions(gp, conn, library_id, Path(lib.path)) if q.file.file_id == file_id), None)
    finally:
        gp.close()
        conn.close()
    if q is None:
        raise HTTPException(status_code=404, detail="This picture doesn't need a choice any more.")
    with closing(gp_store.open_global_db()) as gp:
        shared = [path for path, _ in placement.shared_for(list(q.primaries.values()), placement.group_folders(gp))]
    found = placement.existing_group_folders(q.new_folder_parent, list(q.primaries.values()))
    return {"folders": shared + [f for f in found if f not in shared]}  # the group's own first


@router.post("/libraries/{library_id}/teach/groups/place")
def place_group_picture(library_id: str, body: PlaceIn, request: Request):
    """Put a group picture in one person's folder, a new group folder, or leave it. With
    `remember`, the choice becomes the rule for every picture of exactly these people, here and
    in watched folders, and this folder's other such pictures move now too."""
    lib = _library(request, library_id)
    root = Path(lib.path)
    registry, jm = request.app.state.registry, request.app.state.job_manager
    if jm.blocking_for(library_id):
        raise HTTPException(status_code=409, detail="A job is still running here. Try again when it's done.")
    conn = open_library_db(root)
    gp = gp_store.open_global_db()
    try:
        questions = {q.file.file_id: q for q in placement.library_questions(gp, conn, library_id, root)}
        q = questions.get(body.file_id)
        if q is None:
            raise HTTPException(status_code=404, detail="This picture doesn't need a choice any more.")
        if body.choice == "person":
            dest = next((p for k, p in q.primaries.items() if k == placement.name_key(body.person or "")), None)
            if dest is None:
                raise HTTPException(status_code=422, detail="That person has no folder yet.")
        elif body.choice == "new":
            if not body.folder_name or not body.folder_name.strip():
                raise HTTPException(status_code=422, detail="Type a name for the new folder.")
            dest = str(q.new_folder_parent / safe_folder_name(body.folder_name))
        elif body.choice == "existing":
            if not body.folder_path or not Path(body.folder_path).is_dir():
                raise HTTPException(status_code=422, detail="That folder isn't there any more.")
            dest = str(Path(body.folder_path).resolve())
        else:
            dest = None

        same = [q]
        if body.remember:
            placement.set_group_rule(gp, list(q.file.names.values()), dest)
            key = placement.group_key(set(q.file.names))
            same = [o for o in questions.values() if placement.group_key(set(o.file.names)) == key]
        # Answered: never asked again, whoever's folder is filled next.
        placement.settle_groups(gp, [o.file for o in same])
        if dest is None:
            return {"moved": 0, "remembered": body.remember}
        if body.choice == "new":
            placement.forget_group_folders()
        moves, there = move_copies.split([placement.Placement(o.file, dest) for o in same])
    finally:
        gp.close()
        conn.close()
    copies = move_copies.send(registry, there)
    if not moves:
        return {"moved": 0, "remembered": body.remember, "dest": dest, "to_duplicates": copies}

    def runner(ctx) -> dict:
        g = gp_store.open_global_db()
        try:
            return placement.execute_moves(g, registry, moves, label="group", on_progress=_moving(ctx, moves))
        finally:
            g.close()

    job = jm.run_sync(library_id, "people-move", runner)
    placement.forget_group_folders()  # listed before the move, a folder made by it was missing
    if job.state == "failed":
        raise HTTPException(status_code=500, detail=job.error or "The move failed.")
    return {**job.result, "remembered": body.remember, "dest": dest, "to_duplicates": copies}


@router.get("/auto-file")
def auto_file_libraries():
    """Every watched folder that files new pictures into people's folders."""
    gp = gp_store.open_global_db()
    try:
        return {"library_ids": [r["library_id"] for r in gp.execute("SELECT library_id FROM auto_file_libraries")]}
    finally:
        gp.close()


@router.get("/libraries/{library_id}/auto-file")
def get_auto_file(library_id: str, request: Request):
    _library(request, library_id)
    gp = gp_store.open_global_db()
    try:
        return {"enabled": placement.auto_file_enabled(gp, library_id)}
    finally:
        gp.close()


@router.put("/libraries/{library_id}/auto-file")
def set_auto_file(library_id: str, body: AutoFileIn, request: Request):
    """Opt a watched folder in (or out) of filing new pictures into people's folders by itself."""
    _library(request, library_id)
    gp = gp_store.open_global_db()
    try:
        placement.set_auto_file(gp, library_id, body.enabled)
    finally:
        gp.close()
    return {"enabled": body.enabled}
