"""One person's page (docs/PEOPLE_TAB_V4_DESIGN.md).

  GET  /v1/people-view/person              every file, by folder, and who they are seen with
  GET  /v1/people-view/person/places       why each file lies where it does; where group pictures go
  GET  /v1/people-view/person/faces        what MediaMind knows them by, and what it filed from that
  GET  /v1/people-view/insights            the same in numbers, for everyone
  POST /v1/people-view/person/answer       say who faces are, or not to learn from them -> {changed, job}
  POST /v1/people-view/person/recheck      sort their faces again -> job
  PUT  /v1/people-view/person/home         their own folder
  POST /v1/people-view/person/move-plan    what moving these files to a folder would do
  POST /v1/people-view/person/move         do it -> job
  PUT  /v1/people-view/group-rule          where pictures of exactly these people go

The questions are answered by the screen's process from the People snapshot; the rest by the engine,
which looks the person up by name (core/who.py) and waits for no snapshot.
"""

from __future__ import annotations

import contextlib
import logging
import threading
from contextlib import closing
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from mediamind.core import face_pictures

from mediamind.api.routes.people_hub import NOT_ONE_INDEX, _snap
from mediamind.core import foreground, people_hub, person_faces, person_page, placement, who
from mediamind.core.faces.teach import name_key
from mediamind.core.jobs import Job
from mediamind.core.kept_answers import KEPT_HEADER
from mediamind.store import global_people as gp_store
from mediamind.store import inbox_writes
from mediamind.store.unified_overview import app_wide

logger = logging.getLogger("mediamind.api.person_page")
router = APIRouter(tags=["people-view"], prefix="/people-view")

GONE = "That person is not here any more. Refresh the page."


class AnswerIn(BaseModel):
    person: str
    faces: list[int] = []
    files: list[int] = []  # their faces in these files too
    say: Literal["yes", "no", "learn", "leave_out", "someone"]
    name: str | None = None  # for "someone"


class UndoIn(BaseModel):
    person: str
    undo: str  # from the answer


class RecheckIn(BaseModel):
    person: str
    more: bool = False  # also look through every face nobody named


class HomeIn(BaseModel):
    person: str
    path: str | None = None
    create: bool = False


class MoveIn(BaseModel):
    person: str
    files: list[int] = Field(min_length=1)
    to: str | None = None  # None: the person's own folder
    create: bool = False  # make `to` first
    expected_plan_hash: str | None = None


class GroupRuleIn(BaseModel):
    names: list[str] = Field(min_length=2)
    to: str | None = None  # a folder, "stay", or None
    ask: bool = False  # keep asking; `to` is only the folder picked for them, not a rule


class GroupFoldersIn(BaseModel):
    group: str  # the group's folder
    add: str | None = None
    remove: str | None = None


def _of(request: Request, ref: str, kept: bool = False):
    snap = _snap(request, kept)
    p = snap.find(ref) if snap is not None else None
    if snap is not None and p is None and kept:  # renamed since the snapshot at hand was made
        snap = _snap(request)
        p = snap.find(ref)
    if snap is not None and p is None:
        raise HTTPException(status_code=404, detail=GONE)
    return snap, p


def _who(ref: str) -> who.Who:
    p = who.find(ref)
    if p is None:
        raise HTTPException(status_code=404, detail=GONE)
    return p


@router.get("/person")
def person(request: Request, person: str = Query(...), kept: bool = Query(default=False)):
    snap, p = _of(request, person, kept)
    if snap is None:
        return NOT_ONE_INDEX
    with closing(app_wide()) as conn:
        out = person_page.page(conn, snap, p, request.app.state.registry)
    old = kept and not people_hub.is_current(snap)
    return JSONResponse(out, headers={KEPT_HEADER: "1"} if old else None)


@router.get("/person/places")
def places(request: Request, person: str = Query(...), kept: bool = Query(default=False)):
    """`kept`: right after an answer. The reasons are always read afresh; only which files are theirs
    comes from the snapshot at hand, so this waits for no new one, nor long behind one being made."""
    if kept and (snap := people_hub.at_hand()) is not None and (p := snap.find(person)) is not None:
        with foreground.turn(longest=0.2):
            return JSONResponse(person_page.places(snap, p, request.app.state.registry))
    snap, p = _of(request, person)
    if snap is None:
        return NOT_ONE_INDEX
    with foreground.turn():
        return JSONResponse(person_page.places(snap, p, request.app.state.registry))


@router.get("/person/faces")
def faces(request: Request, person: str = Query(...)):
    snap, p = _of(request, person)
    if snap is None:
        return NOT_ONE_INDEX
    with foreground.turn():
        seen = person_faces.evidence(snap, p)
    # The page asks these in this order: as in Who's who, the next ones' pictures are made ahead.
    queues: dict[str, list] = {}
    for q in seen["questions"]:
        queues.setdefault(q["library_id"], []).append((q["face_id"], 0))
    for library_id, queue in queues.items():
        face_pictures.remember_queue(library_id, queue)
    return JSONResponse(seen)


@router.get("/insights")
def insights(request: Request):
    snap = _snap(request, True)
    if snap is None:
        return NOT_ONE_INDEX
    if snap.insights is None:
        with foreground.turn():
            snap.insights = person_faces.overview(snap)
    return JSONResponse({"ready": True, "people": snap.insights})


@router.post("/person/answer")
def answer(body: AnswerIn, request: Request):
    """Saved at once; the sort that follows from it (what else was filed because of these faces) is
    a job, so the page can show both."""
    p, registry = _who(body.person), request.app.state.registry
    if body.say == "someone" and not (body.name and body.name.strip()):
        raise HTTPException(status_code=422, detail="Say who it is.")
    faces = [*body.faces, *(person_faces.in_files(p, body.files) if body.files else [])]
    done = person_faces.answer(registry, p, faces, body.say, body.name)
    if not done["changed"]:
        raise HTTPException(status_code=409, detail="Those faces changed since you looked. Refresh the page.")
    logger.info("faces of one person answered: %s, %d changed", body.say, done["changed"])
    # Learning from a face again brings back what leaving it out took away, which is nobody's by now.
    job = _recheck(request, p, bare=done["bare"], files=done["files"], more=body.say == "learn") if p.name else None
    return {"changed": done["changed"], "job": job, "undo": done["undo"]}


@router.post("/person/answer/undo")
def undo_answer(body: UndoIn, request: Request):
    p = _who(body.person)
    if (done := person_faces.take_back(p, body.undo)) is None:
        raise HTTPException(status_code=409, detail="That answer can't be undone any more. Answer the face again instead.")
    logger.info("an answer about one person taken back: %d faces", done["changed"])
    job = _recheck(request, p, bare=done["bare"], files=done["files"], more=done["more"]) if p.name else None
    return {"changed": done["changed"], "job": job}


@router.post("/person/recheck", status_code=202)
def recheck(body: RecheckIn, request: Request):
    p = _who(body.person)
    if not p.name:
        raise HTTPException(status_code=422, detail="Name this person first.")
    return _recheck(request, p, more=body.more)


# Answers come faster than faces are sorted: those given while a person's sort runs are taken up by
# that same job when it is through, and only one person is sorted at a time.
_rechecks = threading.Lock()
_asked: dict[str, dict] = {}  # person -> what the next sort of them has to do
_at_work: dict[str, Job] = {}
_sorting = threading.Lock()


def _recheck(request: Request, p: who.Who, more: bool = False, bare: bool = False, files=()):
    from mediamind.api.routes.organize import _snapshot

    registry, jm = request.app.state.registry, request.app.state.job_manager

    def runner(ctx) -> dict | None:
        done: dict | None = None
        try:
            while not ctx.cancelled():
                with _rechecks:
                    if (how := _asked.pop(p.ref, None)) is None:
                        del _at_work[p.ref]
                        return done
                with _sorting:
                    found = person_faces.recheck(registry, who.find(p.ref) or p, ctx=ctx, **how)
                if done is not None:
                    found |= {k: found[k] + done[k] for k in ("taken_back", "added")}
                done = found
            return done
        finally:
            with _rechecks:
                if _at_work.get(p.ref) is ctx._job:
                    del _at_work[p.ref]

    with _rechecks:
        wanted = _asked.setdefault(p.ref, {"more": False, "bare": False, "files": set()})
        wanted["more"] |= more
        wanted["bare"] |= bare
        wanted["files"].update(files)
        if p.ref not in _at_work:
            _at_work[p.ref] = jm.start("", "people-recheck", runner, person=p.name)
        return _snapshot(_at_work[p.ref])


@router.put("/person/home")
def set_home(body: HomeIn, request: Request):
    """Moves nothing: it says where their files belong."""
    from mediamind.api.routes.global_people import _invalidate_cache

    p = _who(body.person)
    if not p.name:
        raise HTTPException(status_code=422, detail="Name this person first.")
    path = _folder(body.path, body.create) if body.path else None
    try:
        kept = person_page.set_home(request.app.state.registry, p, path)
    except LookupError as e:
        raise HTTPException(status_code=409, detail=str(e)) from None
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    _invalidate_cache()
    return {"ok": True, "home": kept}


def _folder(path: str, create: bool) -> str:
    try:
        if create:
            path = str(placement.make_person_folder(Path(path)))
        if not Path(path).expanduser().is_dir():
            raise ValueError("Pick a folder that exists.")
    except (ValueError, OSError) as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    return str(Path(path).expanduser().resolve())


def _dest(body: MoveIn) -> tuple[who.Who, str]:
    p = _who(body.person)
    if body.to:
        return p, body.to
    with closing(gp_store.open_global_db()) as gp:
        home = placement.primary_folders(gp).get(p.key)
    if not home:
        raise HTTPException(status_code=409, detail="Choose this person's folder first.")
    return p, home


@router.post("/person/move-plan")
def move_plan(body: MoveIn, request: Request):
    """Reads the index only; copies are found by the move itself, which leaves them where they are."""
    p, dest = _dest(body)
    return person_page.plan(request.app.state.registry, body.files, dest, p.key)[1]


@router.post("/person/move", status_code=202)
def move(body: MoveIn, request: Request):
    from mediamind.api.routes.global_people import _invalidate_cache
    from mediamind.api.routes.organize import _snapshot

    p, dest = _dest(body)
    registry, jm = request.app.state.registry, request.app.state.job_manager
    moves, about = person_page.plan(registry, body.files, dest, p.key)
    if body.expected_plan_hash and about["plan_hash"] != body.expected_plan_hash:
        raise HTTPException(status_code=409, detail="The files changed since you looked. Try again.")
    if not moves:
        raise HTTPException(status_code=422, detail="Those files are in that folder already.")
    dest = _folder(dest, body.create)

    def runner(ctx) -> dict:
        # Looked up again: another move may have run while this one waited for its turn.
        now = person_page.plan(registry, body.files, dest, p.key)[0]
        return person_page.move(registry, now, f"person-{name_key(p.name or 'unnamed')}", ctx)

    # Nothing else moves or scans these folders until the job ends.
    job = jm.start("", "people-move", runner, folder=dest, person=p.name or "", takes={m.file.library_id for m in moves})
    _invalidate_cache()
    return _snapshot(job)


@router.put("/group-rule")
def group_rule(body: GroupRuleIn, request: Request):
    """Where pictures of exactly these people go, from now on and in every folder. Moves nothing."""
    names = list({name_key(n): " ".join(n.split()) for n in body.names if n.strip()}.values())
    if len(names) < 2:
        raise HTTPException(status_code=422, detail="A group is two people or more.")
    key = placement.group_key({name_key(n) for n in names})
    folder = None if body.to in (None, "stay") else _folder(body.to, False)
    with closing(gp_store.open_global_db()) as gp:
        inbox_writes.set_group_pick(gp, key, folder if body.ask else None)
        if body.ask or body.to is None:
            inbox_writes.drop_group_rules(gp, [key])
            gp.commit()
        else:
            placement.set_group_rule(gp, names, folder)
    return {"ok": True}


@router.get("/group-folders")
def group_folders(group: str = Query(...)):
    """The folders this group keeps pictures of several of its people in."""
    with closing(gp_store.open_global_db()) as gp:
        return {"folders": placement.group_folders(gp).get(placement._real(group), [])}


@router.put("/group-folders")
def set_group_folders(body: GroupFoldersIn):
    """Add or remove a folder for a group's pictures of several people. Moves nothing."""
    added = None if body.add is None else _folder(body.add, False)
    with closing(gp_store.open_global_db()) as gp:
        real = placement._real(body.group)
        rows = [(r["scope"], r["path"]) for r in gp.execute("SELECT scope, path FROM group_folders")]
        if added is not None and not any(placement._real(s) == real and placement._real(p) == placement._real(added)
                                         for s, p in rows):
            inbox_writes.add_group_folder(gp, body.group, added)
        for scope, path in rows:  # the same folder may be named by its drive letter or its share
            if body.remove and placement._real(scope) == real and placement._real(path) == placement._real(body.remove):
                inbox_writes.remove_group_folder(gp, scope, path)
        gp.commit()
        return {"folders": placement.group_folders(gp).get(real, [])}
