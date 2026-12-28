"""What kind of folder this is, and emptying an inbox into people's folders.

  GET  /v1/libraries/{id}/role                  {role, guessed, reason}
  PUT  /v1/libraries/{id}/role                  {role: inbox | people | null}
  GET  /v1/libraries/{id}/inbox/ready           per person: files here, ready to move, their folder;
                                                homes: people's own folders inside this one
  POST /v1/libraries/{id}/inbox/move-plan       {person?, under?, guests?} -> job; result: what Move would do
  POST /v1/libraries/{id}/inbox/move            {person?, under?, guests?, expected_plan_hash} -> job
                                                {people: [...], groups?} the people picked on Suggestions, as
                                                one move (one Undo); groups: also the group pictures a saved
                                                choice has a folder for
  POST /v1/libraries/{id}/inbox/confirm         {person, paths} the user looked at these files of a
                                                guest: they may move out to the guest's own folder
  POST /v1/libraries/{id}/teach/groups/ask-again {paths} group pictures answered earlier: ask again
  POST /v1/libraries/{id}/inbox/remove-copies   {person?, paths} files already in their folder -> Recycle Bin

Every folder uses these, not only an inbox. Only this folder's own index is read (placement.inbox_plan),
and files already inside a person's folder further down stay where they are. Moves go through
placement.execute_moves: copy-then-delete, a manifest, one undoable batch, and the index follows
the files with their names (core/reindex.py). See core/folder_role.py.

In a people folder, a picture of someone whose own folder is elsewhere (a guest) moves out only
after the user confirmed it (placement.waiting_confirm); until then /inbox/ready lists it under
that person's `confirm`. "Move everyone" never takes such files: `guests: true` moves the
confirmed ones, as its own step.
"""

from __future__ import annotations

import logging
import os
import time
from collections import Counter
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from mediamind.core import folder_role, move_copies, placement, whos_who_cache
from mediamind.api.routes.inbox import VERIFY_BUDGET_S
from mediamind.core.faces import teach
from mediamind.store import fingerprints, global_people as gp_store
from mediamind.store.db import open_library_db

logger = logging.getLogger(__name__)

router = APIRouter(tags=["folder-inbox"])

READY_SAMPLE = 4


class RoleIn(BaseModel):
    role: str | None = None


class InboxMoveIn(BaseModel):
    person: str | None = None
    under: str | None = None  # the subfolder the page is narrowed to
    expected_plan_hash: str | None = None
    guests: bool = False  # with no person: the confirmed files of guests, to their own folders
    people: list[str] | None = None  # these people's ready files, each to their own folder
    groups: bool = False  # with `people`: the group pictures "Move everyone" would take, too


class AskAgainIn(BaseModel):
    paths: list[str]  # library-relative


class ConfirmIn(BaseModel):
    person: str
    paths: list[str]  # library-relative


class ResolveCopyIn(BaseModel):
    path: str  # library-relative: the file still waiting
    existing: str  # the identical file already in the person's folder
    action: str  # keep_existing | keep_new | keep_both | delete_both
    permanent: bool = False  # the app asked first, on a drive with no Recycle Bin


class RemoveCopiesIn(BaseModel):
    person: str | None = None
    paths: list[str]  # library-relative, from the plan's already_there_files


def _library(request: Request, library_id: str):
    lib = request.app.state.registry.get(library_id)
    if lib is None:
        raise HTTPException(status_code=404, detail="Unknown library")
    return lib


def role_of(registry, lib) -> dict:
    """The folder's role: the user's choice, else the guess (core/folder_role.guess_role)."""
    if lib.role in folder_role.ROLES:
        return {"role": lib.role, "guessed": False, "reason": ""}
    gp = gp_store.open_global_db()
    try:
        folders = placement.primary_folders(gp).values()
    finally:
        gp.close()
    root = placement._real(str(lib.root))
    inside = sum(1 for f in folders if placement._real(f).startswith(root.rstrip(os.sep) + os.sep))
    members = 0
    try:
        conn = open_library_db(lib.root)
    except Exception:  # offline: guess from the path alone
        conn = None
    if conn is not None:
        try:
            for (provider_id,) in conn.execute("SELECT DISTINCT provider_id FROM faces").fetchall():
                counts = Counter(e.person_id for e in whos_who_cache.examples(conn, lib.id, provider_id))
                members += sum(1 for n in counts.values() if n >= teach.MEMBER_EXAMPLES)
        finally:
            conn.close()
    role, reason = folder_role.guess_role(str(lib.root), inside, members)
    return {"role": role, "guessed": True, "reason": reason}


@router.get("/libraries/{library_id}/role")
def get_role(library_id: str, request: Request):
    registry, lib = request.app.state.registry, _library(request, library_id)
    return whos_who_cache.answer(library_id, ("role",), lambda: role_of(registry, lib), whos_who_cache.plain_json)


@router.put("/libraries/{library_id}/role")
def set_role(library_id: str, body: RoleIn, request: Request):
    """Say what kind of folder this is. Changes how Who's who shows it and how it sorts; moves nothing."""
    if body.role is not None and body.role not in folder_role.ROLES:
        raise HTTPException(status_code=422, detail="role is inbox, people or null")
    registry = request.app.state.registry
    lib = registry.set_role(_library(request, library_id).id, body.role)
    logger.info("folder role: %s is now %s", lib.name, body.role or "unset")
    return role_of(registry, lib)


def _everyone(lib, moves: list[placement.Placement], under: str | None) -> list[placement.Placement]:
    """What "Move everyone" takes. An inbox is emptied; any other folder only files its pictures
    into people's folders inside it, so one click never carries a collection out of the folder."""
    if lib.role == folder_role.INBOX:
        return moves
    here = placement.scope(lib.root, under)
    return [m for m in moves if placement.inside(m.dest, here)]


def _split(lib, gp, conn, moves: list[placement.Placement]) -> tuple[list[placement.Placement], list[placement.Placement]]:
    """(moves that may go, moves waiting for the user to confirm them). An inbox is emptied as it is."""
    if lib.role == folder_role.INBOX:
        return moves, []
    return placement.waiting_confirm(moves, lib.root, placement.confirmed_moves(gp, conn))


def _plan(registry, lib, person: str | None, ctx=None, under: str | None = None, guests: bool = False,
          people: list[str] | None = None, groups: bool = False) -> tuple[list[placement.Placement], list[placement.Placement], dict]:
    """(moves, already there, summary) for this folder, or one person in it, or the people picked."""
    conn = open_library_db(lib.root)
    gp = gp_store.open_global_db()
    try:
        if ctx is not None:
            ctx.report_progress(0, 0, "checking", lib.name)
        moves, questions = placement.inbox_plan(gp, conn, lib.id, lib.root, person, under)
        moves, waiting = _split(lib, gp, conn, moves)
    finally:
        gp.close()
        conn.close()
    if person is not None:
        # What that person's page counts as ready. Group pictures with a folder go with everyone's.
        moves = [m for m in moves if len(m.file.names) == 1]
    elif people is not None:
        picked = {placement.name_key(p) for p in people}
        moves = ([m for m in moves if len(m.file.names) == 1 and next(iter(m.file.names)) in picked]
                 + ([m for m in _everyone(lib, moves, under) if len(m.file.names) > 1] if groups else []))
    else:
        moves = ([m for m in moves if placement.leaves(m, lib.root)] if guests and lib.role != folder_role.INBOX
                 else _everyone(lib, moves, under))
    moves, there = move_copies.split(
        moves, (lambda d, t, what: ctx.report_progress(d, t, "comparing", what)) if ctx else None)
    per_dest: dict[str, dict] = {}
    for m in moves:
        d = per_dest.setdefault(m.dest, {"folder": m.dest, "names": sorted(m.file.names.values(), key=str.casefold),
                                         "moves": 0})
        d["moves"] += 1
    return moves, there, {
        "person": person, "moves": len(moves), "destinations": sorted(per_dest.values(), key=lambda d: -d["moves"]),
        "groups_waiting": len(questions), "already_there": len(there), "confirm_waiting": len(waiting),
        "already_there_files": placement.copies_out(there),
        "plan_hash": placement.plan_hash(moves),
    }


@router.get("/libraries/{library_id}/inbox/ready")
def ready(library_id: str, request: Request, under: str | None = None):
    """Per named person in this folder: their files here, how many are ready to move (pictures of
    them alone, or of a group with a rule), and their folder. Counts only: nothing on disk is read."""
    lib = _library(request, library_id)
    return whos_who_cache.answer(library_id, ("ready", under), lambda: ready_for(lib, under), whos_who_cache.plain_json)


def ready_for(lib, under: str | None = None) -> dict:
    """GET /inbox/ready for this folder. Suggestions (api/routes/notices.py) reads the same answer,
    so an entry there says exactly what Who's who shows."""
    conn = open_library_db(lib.root)
    gp = gp_store.open_global_db()
    try:
        folders = placement.primary_folders(gp)
        files = placement.loose(placement._named_files(conn, lib.id, lib.root), folders, placement.scope(lib.root, under))
        rules, settled = placement.group_rules(gp), placement.settled_groups(gp)
        moves, questions = placement.classify(files, folders, rules, settled=settled)
        moves, waiting = _split(lib, gp, conn, moves)
        # Their folder has an exact copy: answered on Duplicates, not ready to move.
        listed = move_copies.listed(gp, conn, lib.root, moves)
        copies: dict[str, list[str]] = {}
        for m in moves:
            if m.file.path in listed and len(m.file.names) == 1:
                copies.setdefault(next(iter(m.file.names)), []).append(m.file.path)
        moves = [m for m in moves if m.file.path not in listed]
        ids = {}
        for r in conn.execute("SELECT id, name FROM persons WHERE name IS NOT NULL ORDER BY id"):
            ids.setdefault(teach.name_key(r["name"]), r["id"])
    finally:
        gp.close()
        conn.close()
    here: Counter = Counter()
    display: dict[str, str] = {}
    for f in files:
        for k, n in f.names.items():
            here[k] += 1
            display.setdefault(k, n)
    ready_files: dict[str, list[str]] = {}
    for m in moves:
        if len(m.file.names) == 1:
            ready_files.setdefault(next(iter(m.file.names)), []).append(m.file.path)
    # People with no folder yet: the files of them alone, which a folder would make ready.
    no_folder: dict[str, list[str]] = {}
    for f in files:
        if len(f.names) == 1 and not f.held and (k := next(iter(f.names))) not in folders:
            no_folder.setdefault(k, []).append(f.path)
    confirm: dict[str, list[str]] = {}
    for m in waiting:
        confirm.setdefault(next(iter(m.file.names)), []).append(m.file.path)
    # Pictures of each person with others named in them, by where they stand
    # (placement.group_state): they are answered in Group pictures, not on the person's page.
    groups: dict[str, dict[str, list[str]]] = {}
    for f in files:
        state = placement.group_state(f, folders, rules, settled)
        if state is None:
            continue
        for k in f.names:
            groups.setdefault(k, {s: [] for s in placement.GROUP_STATES})[state].append(f.path)
    inbox = lib.role == folder_role.INBOX
    # Files of one person with another face that needs the user, per person: `check` when the
    # sort has an open question about that face, `other` when nobody has looked at it.
    check: dict[str, list] = {}
    other: dict[str, list] = {}
    for f in files:
        if len(f.names) != 1 or not f.held:
            continue
        key = next(iter(f.names))
        asked = [h for h in f.held if h.suggestion is not None]
        pick = max(asked or f.held, key=lambda h: h.width)
        (check if asked else other).setdefault(key, []).append(
            {"path": f.path, "face_id": pick.face_id, "suggestion": pick.suggestion or None})
    people = [{"person_id": ids.get(k), "name": display[k], "files_here": n, "ready": len(ready_files.get(k, [])),
               # What their page lists first, exactly: the files counted in `ready`, or, with no
               # folder yet, their files that wait for one.
               "files": ready_files.get(k, []) if k in folders else no_folder.get(k, []),
               "ready_sample": ready_files.get(k, [])[:READY_SAMPLE],  # a few of them, for pictures
               "folder": folders.get(k), "check": check.get(k, []), "other": other.get(k, []),
               # Waiting for the user to look at them before they leave this folder.
               "confirm": confirm.get(k, []),
               "copies": copies.get(k, []),
               "groups": groups.get(k, {s: [] for s in placement.GROUP_STATES}),
               # Their folder is outside this one: their files here leave it when moved.
               "leaving": not inbox and folders.get(k) is not None and not placement.within(folders[k], str(lib.root))}
              for k, n in here.items()]
    people.sort(key=lambda p: (p["folder"] is None, -p["files_here"], p["name"].casefold()))
    everyone = _everyone(lib, moves, under)
    return {"people": people, "ready_total": len(everyone), "groups_waiting": len(questions),
            # The part of ready_total on nobody's page: group pictures a saved choice has a folder for.
            "groups_ready": [m.file.path for m in everyone if len(m.file.names) > 1],
            # Guests' files the user confirmed, ready for their own folders (a separate Move), and
            # those still waiting to be looked at. Both 0 in an inbox.
            "guests_ready_total": 0 if inbox else sum(1 for m in moves if placement.leaves(m, lib.root)),
            "confirm_total": len(waiting),
            "copies_total": len(listed),
            "no_folder_files": sum(1 for f in files if len(f.names) == 1 and next(iter(f.names)) not in folders),
            # People's own folders inside this one (library-relative): the page shows only the
            # files that lie in this folder itself, not those already in someone's folder below.
            "homes": placement.homes_in(lib.root, folders)}


@router.post("/libraries/{library_id}/inbox/move-plan", status_code=202)
def start_move_plan(library_id: str, body: InboxMoveIn, request: Request):
    """What Move would do, as a job: comparing with what is already in each folder reads the disk."""
    from mediamind.api.routes.organize import _snapshot

    lib = _library(request, library_id)
    registry = request.app.state.registry
    return _snapshot(request.app.state.job_manager.start(
        library_id, "inbox-move-plan", lambda ctx: _plan(registry, lib, body.person, ctx, body.under, body.guests)[2],
        folder=placement.scope(lib.root, body.under), person=body.person or ""))


@router.post("/libraries/{library_id}/inbox/move", status_code=202)
def move(library_id: str, body: InboxMoveIn, request: Request):
    """Move this inbox's files (one person's, or everyone's ready) into their folders."""
    from mediamind.api.routes.global_people import _invalidate_cache
    from mediamind.api.routes.organize import _snapshot

    lib = _library(request, library_id)
    if body.people is not None and (body.person is not None or body.guests):
        raise HTTPException(status_code=422, detail="people goes without person and guests")
    registry, jm = request.app.state.registry, request.app.state.job_manager

    def runner(ctx) -> dict:
        moves, there, summary = _plan(registry, lib, body.person, ctx, body.under, body.guests, body.people, body.groups)
        # No hash: the app asks from the ready counts and queues at once; the plan is worked out here.
        if body.expected_plan_hash is not None and summary["plan_hash"] != body.expected_plan_hash:
            raise ValueError("The files changed since you looked. Open Move again.")
        copies = {"already_there_files": summary["already_there_files"], "to_duplicates": move_copies.send(registry, there)}
        if not moves:
            return {"planned": 0, "moved": 0, "errors": []} | copies
        label = "inbox-" + (placement.name_key(body.person) if body.person else "guests" if body.guests
                             else "picked" if body.people is not None else "everyone")
        gp = gp_store.open_global_db()
        try:
            return placement.execute_moves(
                gp, registry, moves, label=label, should_cancel=ctx.cancelled,
                on_progress=lambda d, t: ctx.report_progress(d, t, "moving", Path(moves[min(d, len(moves) - 1)].file.path).name)
            ) | copies
        finally:
            gp.close()

    job = jm.start(library_id, "people-move", runner, folder=placement.scope(lib.root, body.under), person=body.person or "")
    _invalidate_cache()
    return _snapshot(job)


@router.post("/libraries/{library_id}/teach/groups/ask-again")
def ask_again(library_id: str, body: AskAgainIn, request: Request):
    """Group pictures the user wants to be asked about again: their answer (kept here, or placed
    in a group folder) and any rule saved for exactly their people are forgotten, so they come
    back in Group pictures. Nothing moves."""
    lib = _library(request, library_id)
    wanted = {p.replace("\\", "/").casefold() for p in body.paths}
    conn = open_library_db(lib.root)
    gp = gp_store.open_global_db()
    try:
        files = [f for f in placement._named_files(conn, lib.id, lib.root)
                 if f.path.replace("\\", "/").casefold() in wanted]
        pictures, rules = placement.ask_again(gp, files)
    finally:
        gp.close()
        conn.close()
    from mediamind.api.routes.global_people import _invalidate_cache

    _invalidate_cache()
    logger.info("library %s: %d group picture(s) to ask about again, %d rule(s) forgotten", lib.name, pictures, rules)
    return {"pictures": pictures, "rules": rules}


@router.post("/libraries/{library_id}/inbox/confirm")
def confirm(library_id: str, body: ConfirmIn, request: Request):
    """The user looked at these files of one person and says they may leave this folder for that
    person's own folder. Only files where that person is named count; nothing moves here."""
    lib = _library(request, library_id)
    key = placement.name_key(body.person)
    wanted = {p.replace("\\", "/").casefold() for p in body.paths}
    conn = open_library_db(lib.root)
    gp = gp_store.open_global_db()
    try:
        files = [f for f in placement._named_files(conn, lib.id, lib.root)
                 if f.path.replace("\\", "/").casefold() in wanted and key in f.names]
        n = placement.confirm_moves(gp, files, key)
    finally:
        gp.close()
        conn.close()
    logger.info("inbox %s: %d file(s) of one person confirmed to move to their folder", lib.name, n)
    return {"confirmed": n}


def _remove(path: Path, permanent: bool) -> None:
    from mediamind.core import fsops

    report = fsops.delete_entries([path], permanent=permanent)
    if report.errors:
        raise HTTPException(status_code=409, detail=report.errors[0].error)


@router.post("/libraries/{library_id}/copies/resolve")
def resolve_copy(library_id: str, body: ResolveCopyIn, request: Request):
    """What the user chose after seeing both files side by side. The file that goes is only removed
    once the one that stays is where it should be."""
    from mediamind.store.missing_files import forget_missing

    if body.action not in ("keep_existing", "keep_new", "keep_both", "delete_both"):
        raise HTTPException(status_code=422, detail="action is keep_existing, keep_new, keep_both or delete_both")
    lib = _library(request, library_id)
    registry = request.app.state.registry
    new, old = lib.root / body.path, Path(body.existing)
    gp = gp_store.open_global_db()
    try:
        allowed = [Path(x.path) for x in registry.list()] + [Path(f).parent for f in placement.primary_folders(gp).values()]
        real_old = placement._real(str(old.resolve()))
        if (not new.resolve().is_relative_to(lib.root.resolve())
                or not any(real_old.startswith(placement._real(str(a)).rstrip(os.sep) + os.sep) for a in allowed)):
            raise HTTPException(status_code=422, detail="That file is outside your folders.")
        if not new.is_file() or not old.is_file() or os.path.samefile(new, old) or new.stat().st_size != old.stat().st_size:
            raise HTTPException(status_code=409, detail="The files changed since you looked. Nothing was done.")
        conn = open_library_db(lib.root)
        try:
            if body.action in ("keep_new", "keep_both"):
                f = next((f for f in placement._named_files(conn, lib.id, lib.root) if f.path == body.path), None)
                if f is None:
                    raise HTTPException(status_code=409, detail="This file has no name any more. Nothing was done.")
                moved = placement.execute_moves(gp, registry, [placement.Placement(f, str(old.parent))], label="inbox-copy")
                if not moved["moved"]:
                    raise HTTPException(status_code=409, detail="Could not move the file. Nothing was removed.")
                if body.action == "keep_new":
                    _remove(old, body.permanent)
                    fingerprints.forget(gp, str(old))
            elif body.action == "keep_existing":
                _remove(new, body.permanent)
            else:
                _remove(new, body.permanent)
                _remove(old, body.permanent)
                fingerprints.forget(gp, str(old))
            forget_missing(conn, lib.root, [str(new), str(old)])
        finally:
            conn.close()
    finally:
        gp.close()
    logger.info("copy resolved in %s: %s", lib.name, body.action)
    return {"ok": True}


@router.post("/libraries/{library_id}/inbox/remove-copies")
def remove_copies(library_id: str, body: RemoveCopiesIn, request: Request):
    """Send files whose identical copy is already in their person's folder to the Recycle Bin.
    Checked again now, file by file: one whose copy is gone stays where it is."""
    from mediamind.core import fsops
    from mediamind.store.missing_files import forget_missing

    lib = _library(request, library_id)
    _, there, _ = _plan(request.app.state.registry, lib, body.person)
    still = {m.file.path: m for m in there}
    paths, deadline = [], time.monotonic() + VERIFY_BUDGET_S
    listings: dict = {}  # each destination folder is listed once
    for p in body.paths:
        try:
            if p in still and placement.safe_to_remove(still[p], deadline, listings):
                paths.append(lib.root / p)
        except TimeoutError:
            logger.warning("inbox %s: too large to compare in full here; kept the rest", lib.name)
            break
    report = fsops.delete_entries(paths, permanent=False) if paths else None
    conn = open_library_db(lib.root)
    try:
        forget_missing(conn, lib.root, [str(p) for p in paths])
    finally:
        conn.close()
    removed = report.handled if report else 0
    logger.info("inbox %s: %d file(s) already in their folder sent to the Recycle Bin, %d kept", lib.name,
                removed, len(body.paths) - removed)
    return {"removed": removed, "kept": len(body.paths) - removed,
            "errors": [e.error for e in report.errors][:5] if report else []}
