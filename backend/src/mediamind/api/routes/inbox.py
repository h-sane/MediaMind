"""The Suggestions inbox: what the watched folders picked up (docs/WATCHDOG_PLAN.md §5, §8).

  GET  /v1/inbox
  POST /v1/inbox/filed/{id}/undo | /dismiss
  POST /v1/inbox/copies/{id}/keep | /remove          (remove: Recycle Bin, the app asked first)
  POST /v1/inbox/unknown-groups/{id}/name {name} | /dismiss | /merge {others} | /apart {other}
  POST /v1/inbox/needs-home/dismiss {name}           (the folder itself is set with
       PUT /v1/libraries/{id}/teach/people/{person_id}/primary-location)

"Is this Kestrel?" questions stay on GET /v1/libraries/{id}/pending?arrived=true.
"""

from __future__ import annotations

import csv
import dataclasses
import json
import logging
import time
from itertools import islice
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from mediamind.api.routes.duplicates import thumbnail_response
from mediamind.api.routes.pending import ARRIVAL_WINDOW_SECONDS
from mediamind.config import fs_ops_dir
from mediamind.core import copies, home_prompts, placement, safety, unknown_faces
from mediamind.core.arrivals import AUTO_FILE_LABEL
from mediamind.core.faces import score_memory, teach
from mediamind.core.global_people import execute_undo, plan_undo
from mediamind.core.hashing import hash_file, is_sampled, same_bytes, sampled_hash
from mediamind.core.ingest import picture_hash
from mediamind.core.libraries import LibraryRegistry
from mediamind.core.scanner import kind_of
from mediamind.store import fingerprints, inbox_writes
from mediamind.store import global_people as gp_store
from mediamind.store import unified_overview
from mediamind.store.db import open_library_db, reads_unified

router = APIRouter(tags=["inbox"])
logger = logging.getLogger(__name__)

FILED_WINDOW_SECONDS = 7 * 24 * 3600
MAX_SAMPLES = 6


class NameIn(BaseModel):
    name: str


def _moved_to(manifest_path: str, limit: int) -> list[str]:
    try:
        with open(manifest_path, newline="", encoding="utf-8") as fh:
            moved = (r["destination"] for r in csv.DictReader(fh) if r.get("action") == "moved")
            return list(islice(moved, limit))  # a batch can hold thousands; stop at the samples
    except OSError:
        return []


def _filed(gp, samples: int = MAX_SAMPLES) -> list[dict]:
    rows = gp.execute(
        """SELECT rowid AS id, library_id, person_names, dest_folder, ok_count, manifest_path, started_at
           FROM global_move_actions
           WHERE label = ? AND dry_run = 0 AND undone = 0 AND started_at > ?
             AND rowid NOT IN (SELECT move_id FROM inbox_dismissed)
           ORDER BY started_at DESC""",
        (AUTO_FILE_LABEL, time.time() - FILED_WINDOW_SECONDS)).fetchall()
    return [{"id": r["id"], "library_id": r["library_id"] or "", "person_names": json.loads(r["person_names"] or "[]"),
             "dest_folder": r["dest_folder"], "count": r["ok_count"] or 0,
             "sample_paths": _moved_to(r["manifest_path"], samples), "at": r["started_at"],
             "can_undo": bool(r["manifest_path"]) and Path(r["manifest_path"]).is_file()} for r in rows]


def _copies(gp) -> list[dict]:
    """Undecided copies whose other file was not deleted since. `other_state` is "offline" while its
    drive is away: the match comes from the index, so it is shown all the same."""
    presence = copies.Presence(LibraryRegistry().list())
    return [{"id": r["id"], "kind": r["kind"], "library_id": r["library_id"], "path": r["path"],
             "other_path": r["other_path"], "other_library_id": r["other_library_id"],
             "other_folder": r["other_folder"], "at": r["at"], "other_state": state}
            for r in gp.execute("SELECT * FROM arrival_copies WHERE resolved IS NULL ORDER BY at DESC, id DESC").fetchall()
            if r["size"] != 0 and (state := presence.state(r["other_path"])) != copies.GONE]


def _recent_arrivals(gp, watched) -> tuple[list[dict], list[dict]]:
    """Group pictures among recent arrivals of each watched folder, waiting for a folder answer,
    and the named people among them who have no home folder yet (one card per name, however
    many folders they arrived in)."""
    primaries, rules, settled = placement.primary_folders(gp), placement.group_rules(gp), placement.settled_groups(gp)
    skip = home_prompts.dismissed(gp)
    groups: list[dict] = []
    homes: dict[str, dict] = {}
    since = time.time() - ARRIVAL_WINDOW_SECONDS
    if reads_unified():  # one query says which folders took anything in; the rest are not opened
        have = unified_overview.folders_with_arrivals(since)
        watched = [lib for lib in watched if lib.id in have]
    for lib in watched:
        try:
            conn = open_library_db(lib.root)
        except Exception:  # offline: nothing to ask about until it's back
            continue
        try:
            ids = [r["id"] for r in conn.execute(
                "SELECT fi.id FROM files fi JOIN watch_arrivals wa ON wa.path = fi.path WHERE wa.arrived_at > ?",
                (since,))]
            named = placement._named_files(conn, lib.id, lib.root, ids)
            _, questions = placement.classify(named, primaries, rules, settled=settled)
            homeless = home_prompts.without_home(named, primaries, skip)
            person_ids = {teach.name_key(r["name"]): r["id"]
                          for r in conn.execute("SELECT id, name FROM persons WHERE name IS NOT NULL ORDER BY id DESC")}
        finally:
            conn.close()
        if questions:
            groups.append({"library_id": lib.id, "library_name": lib.name, "count": len(questions)})
        for key, (name, count) in homeless.items():
            if key not in person_ids:
                continue
            entry = homes.setdefault(key, {"name": name, "library_id": lib.id, "person_id": person_ids[key], "count": 0})
            entry["count"] += count
    return groups, sorted(homes.values(), key=lambda h: h["name"].casefold())


@router.get("/inbox")
def get_inbox(request: Request) -> dict:
    registry = request.app.state.registry
    watched = [lib for lib in registry.list() if lib.watched]
    gp = gp_store.open_global_db()
    try:
        groups, homes = _recent_arrivals(gp, watched)
        return {
            "watching": {"count": len(watched), "names": [lib.name for lib in watched[:3]]},
            "filed": _filed(gp),
            "unknown_groups": unknown_faces.open_groups(gp),
            "copies": _copies(gp),
            "group_pictures": groups,
            "needs_home": homes,
        }
    finally:
        gp.close()


def _filed_row(gp, move_id: int):
    row = gp.execute("SELECT rowid AS id, library_id, manifest_path FROM global_move_actions WHERE rowid = ? AND label = ?",
                     (move_id, AUTO_FILE_LABEL)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Unknown filed batch")
    return row


@router.post("/inbox/filed/{move_id}/undo")
def undo_filed(move_id: int, request: Request) -> dict:
    """Put a filed batch back where it arrived. Those files are never filed by themselves again."""
    registry, jm = request.app.state.registry, request.app.state.job_manager
    gp = gp_store.open_global_db()
    try:
        row = _filed_row(gp, move_id)
        plan = plan_undo(gp, registry, row["manifest_path"])
    finally:
        gp.close()
    if plan is None:
        raise HTTPException(status_code=409, detail="This batch can't be undone any more.")
    for library_id in plan.involved_libraries:
        if jm.blocking_for(library_id) is not None:
            raise HTTPException(status_code=409, detail="A job is still running there. Try again when it's done.")

    def runner(ctx) -> dict:
        g = gp_store.open_global_db()
        try:
            inbox_writes.decline_filing_of(g, [str(op.source) for op in plan.ops])
            g.commit()
            res = execute_undo(g, plan, on_progress=lambda d, t: ctx.report_progress(d, t, "undoing"),
                               should_cancel=ctx.cancelled, registry=registry)
            return {k: res[k] for k in ("planned", "handled", "ok")}
        finally:
            g.close()

    job = jm.start(row["library_id"] or "", "auto-file-undo", runner,
                   folder=plan.ops[0].dest_folder if plan.ops else "")
    return {"status": "started", "job_id": job.id}


@router.post("/inbox/filed/{move_id}/dismiss")
def dismiss_filed(move_id: int) -> dict:
    gp = gp_store.open_global_db()
    try:
        _filed_row(gp, move_id)
        inbox_writes.dismiss_filed(gp, move_id)
        gp.commit()
    finally:
        gp.close()
    return {"status": "ok"}


def _copy_row(gp, copy_id: int):
    row = gp.execute("SELECT * FROM arrival_copies WHERE id = ? AND resolved IS NULL", (copy_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Unknown copy")
    return row


def _resolve(gp, copy_id: int, how: str) -> None:
    inbox_writes.resolve_arrival_copy(gp, copy_id, how)
    gp.commit()


@router.get("/inbox/copies/{copy_id}/thumbnail")
def copy_thumbnail(copy_id: int, side: str = "new", size: int = Query(default=256, ge=64, le=1024)):
    """A preview of one side of a pair ("new" or "there"). Kept by content, so one made before
    still shows while the file's drive is away."""
    gp = gp_store.open_global_db()
    try:
        row = _copy_row(gp, copy_id)
        path = row["path"] if side == "new" else row["other_path"]
        known = gp.execute("SELECT content_hash FROM fingerprints WHERE path = ?", (path,)).fetchone()
    finally:
        gp.close()
    content_hash = known["content_hash"] if known else row["content_hash"] if side == "new" or row["kind"] == "exact" else None
    return thumbnail_response(Path(path), kind_of(Path(path)), size, content_hash)


@router.post("/inbox/copies/{copy_id}/keep")
def keep_copy(copy_id: int) -> dict:
    gp = gp_store.open_global_db()
    try:
        _copy_row(gp, copy_id)
        _resolve(gp, copy_id, "kept")
    finally:
        gp.close()
    return {"status": "ok"}


def _unreadable(exc: OSError) -> str:
    return f"couldn't be read right now, so its drive may be busy or locked ({exc.strerror or type(exc).__name__})"


def _not_there(path: Path) -> str | None:
    """Why `path` can't be counted on as a copy, or None when it is there."""
    try:
        path.stat()
    except FileNotFoundError:
        return "is gone"
    except OSError as exc:
        return _unreadable(exc)
    return None


def _not_lookalike(other: Path, arrived: Path) -> str | None:
    """Why `other` can't be counted on as the same picture as `arrived`, or None when it still
    looks like it. A missing arrived file is the other check's to report."""
    problem = _not_there(other)
    if problem or _not_there(arrived):
        return problem
    a, b = picture_hash(arrived), picture_hash(other)
    if a and b and fingerprints.tells_apart(a) and bin(int(a, 16) ^ int(b, 16)).count("1") <= fingerprints.LOOKALIKE_DISTANCE:
        return None
    return "no longer looks like the other copy"


def _not_same(path: Path, h: str | None, expected_size: int | None) -> str | None:
    """Why `path` is not the file the copy check saw, or None when it still is. A drive that
    doesn't answer is named as such, never as a changed file."""
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        return "is gone"
    except OSError as exc:
        return _unreadable(exc)
    if h is None or expected_size and size != expected_size:
        return "changed"
    try:
        actual = sampled_hash(path, size) if is_sampled(h) else hash_file(path)
    except OSError as exc:
        return _unreadable(exc)
    return None if actual == h else "changed"


# The app gives up on a request after 100 s; a comparison it is waiting for stops before that.
VERIFY_BUDGET_S = 80.0


def _why_not_removable(row, side: str, budget: float | None = VERIFY_BUDGET_S) -> str | None:
    """`budget` None: in a job, which nothing gives up on."""
    """None when the files are still what the copy check saw and the side to remove is never the
    last copy; otherwise which file failed the check and why."""
    arrived, other = Path(row["path"]), Path(row["other_path"])
    h, size = row["content_hash"], row["size"]
    checks = [("The copy that arrived", lambda: _not_same(arrived, h, size)),
              ("The copy already there", lambda: _not_same(other, h, size) if row["kind"] == "exact" else _not_lookalike(other, arrived))]
    if side == "there":
        checks.reverse()
    for label, check in checks:
        problem = check()
        if problem:
            return f"{label} {problem}."
    if row["kind"] == "exact" and is_sampled(h):  # a sample is no proof: read both through
        try:
            if not same_bytes(arrived, other, None if budget is None else time.monotonic() + budget):
                return "The two files are not identical."
        except TimeoutError:
            return "These are too large to compare while you wait. Pick it together with another copy: several are checked in the background."
        except OSError as exc:
            return f"A copy {_unreadable(exc)}."
    return None


@router.post("/inbox/copies/{copy_id}/remove")
def remove_copy(copy_id: int, permanent: bool = False) -> dict:
    """Send the arrived copy to the Recycle Bin, only if it is still the same file the copy check
    saw. Deleted for good only with `permanent`, which the app sends after asking, on a drive with
    no Recycle Bin (where a Recycle Bin request could otherwise delete it for good unasked)."""
    gp = gp_store.open_global_db()
    try:
        _remove_side(gp, _copy_row(gp, copy_id), "new", permanent, "inbox-remove-copy")
    finally:
        gp.close()
    return {"status": "ok"}


def _trash_copy(gp, row, targets: list[Path], permanent: bool, how: str, label: str) -> None:
    if not permanent and not all(safety.recycle_bin_supported(t) for t in targets):
        raise HTTPException(status_code=409, detail="This drive has no Recycle Bin. Nothing was removed.")
    report = safety.trash(targets, permanent=permanent, manifest_path=safety.new_manifest_path(fs_ops_dir(), label))
    if report.errors:
        raise HTTPException(status_code=409, detail=report.errors[0].error or "Could not move it to the Recycle Bin.")
    for target in targets:
        fingerprints.forget(gp, str(target))
    _resolve(gp, row["id"], how)


SIDES = ("new", "there", "both")


def _remove_side(gp, row, side: str, permanent: bool, label: str, budget: float | None = VERIFY_BUDGET_S) -> None:
    """new: the copy that arrived; there: the one already there; both: the two of them. Only while
    the files are still what the copy check saw; otherwise nothing is removed (409)."""
    problem = _why_not_removable(row, side, budget)
    if problem:
        logger.warning("inbox: copy %s not removed (side %s): %s", row["id"], side, problem)
        raise HTTPException(status_code=409, detail=f"{problem} Nothing was removed.")
    targets = {"new": [Path(row["path"])], "there": [Path(row["other_path"])],
               "both": [Path(row["path"]), Path(row["other_path"])]}[side]
    how = {"new": "removed", "there": "removed-other", "both": "removed-both"}[side]
    _trash_copy(gp, row, targets, permanent, how, label)


@router.post("/inbox/copies/{copy_id}/remove-both")
def remove_both_copies(copy_id: int, permanent: bool = False) -> dict:
    """Send both the arrived copy and the one already there to the Recycle Bin (the app asked
    first, naming both), only while both are still what the copy check saw."""
    gp = gp_store.open_global_db()
    try:
        _remove_side(gp, _copy_row(gp, copy_id), "both", permanent, "inbox-remove-both-copies")
    finally:
        gp.close()
    return {"status": "ok"}


@router.post("/inbox/copies/{copy_id}/remove-other")
def remove_other_copy(copy_id: int, permanent: bool = False) -> dict:
    """Keep the file that just arrived and send the copy that was already there to the Recycle
    Bin, only if both are still what the copy check saw. `permanent` as in remove_copy."""
    gp = gp_store.open_global_db()
    try:
        _remove_side(gp, _copy_row(gp, copy_id), "there", permanent, "inbox-remove-other-copy")
    finally:
        gp.close()
    return {"status": "ok"}


class CopyIdsIn(BaseModel):
    ids: list[int]
    permanent: bool = False
    side: str = "new"  # "new", "there" or "both" (see _remove_side)
    library_id: str = ""  # the folder whose page asked: the job is listed under it


@router.post("/inbox/copies/remove")
def remove_copies(body: CopyIdsIn, request: Request) -> dict:
    """Remove many arrived copies in a job, each checked as remove_copy does; one that changed or
    can't go to the Recycle Bin is skipped and reported, the rest go on."""
    if not body.ids:
        raise HTTPException(status_code=422, detail="No copies given.")
    if body.side not in SIDES:
        raise HTTPException(status_code=422, detail="side is new, there or both.")
    ids, permanent, side = list(dict.fromkeys(body.ids)), body.permanent, body.side

    def runner(ctx) -> dict:
        removed, skipped = 0, []
        g = gp_store.open_global_db()
        try:
            for i, copy_id in enumerate(ids):
                if ctx.cancelled():
                    break
                ctx.report_progress(i, len(ids), "removing")
                try:
                    row = _copy_row(g, copy_id)
                    gone = Path(row["other_path"] if side == "there" else row["path"])
                    ctx.report_progress(i, len(ids), "removing", gone.name, folder=str(gone.parent))
                    _remove_side(g, row, side, permanent, "inbox-remove-copies", budget=None)
                    removed += 1
                except HTTPException as e:
                    logger.info("Copy %s not removed: %s", copy_id, e.detail)
                    skipped.append({"id": copy_id, "reason": e.detail})
                except Exception as e:  # one bad file never stops the rest
                    logger.exception("Copy %s not removed", copy_id)
                    skipped.append({"id": copy_id, "reason": str(e)})
            ctx.report_progress(len(ids), len(ids), "removing")
        finally:
            g.close()
        return {"planned": len(ids), "removed": removed, "skipped": skipped}

    job = request.app.state.job_manager.start(body.library_id, "inbox-remove-copies", runner)
    return {"status": "started", "job_id": job.id}


class FaceRefIn(BaseModel):
    library_id: str
    face_id: int


@router.post("/inbox/unknown-groups/{group_id}/drop")
def drop_unknown_face(group_id: int, body: FaceRefIn) -> dict:
    """"Not this one": one face leaves the group, so naming the rest leaves it alone."""
    gp = gp_store.open_global_db()
    try:
        if not unknown_faces.drop_face(gp, group_id, body.library_id, body.face_id):
            raise HTTPException(status_code=404, detail="That face isn't in this group any more.")
    finally:
        gp.close()
    return {"status": "ok"}


class PathIn(BaseModel):
    path: str


@router.post("/inbox/filed/{move_id}/undo-one")
def undo_filed_one(move_id: int, body: PathIn, request: Request) -> dict:
    """Put one filed picture back where it arrived ("Not them"). It is never filed by itself again.
    The batch stays on Suggestions until its last picture is back."""
    registry, jm = request.app.state.registry, request.app.state.job_manager
    gp = gp_store.open_global_db()
    try:
        row = _filed_row(gp, move_id)
        plan = plan_undo(gp, registry, row["manifest_path"])
        if plan is None:
            raise HTTPException(status_code=409, detail="This batch can't be undone any more.")
        target = Path(body.path)
        ops = [op for op in plan.ops if Path(op.source) == target]
        if not ops:
            raise HTTPException(status_code=409, detail="That picture isn't where it was filed any more.")
        for library_id in plan.involved_libraries:
            if jm.blocking_for(library_id) is not None:
                raise HTTPException(status_code=409, detail="A job is still running there. Try again when it's done.")
        inbox_writes.decline_filing_of(gp, [str(target)])
        gp.commit()
        last = len(plan.ops) == 1
        res = execute_undo(gp, dataclasses.replace(plan, ops=ops), registry=registry, mark_undone=last)
    finally:
        gp.close()
    if not res["ok"]:
        error = next((e["error"] for e in res["entries"] if e["error"]), None)
        raise HTTPException(status_code=409, detail=error or "It could not be moved back.")
    return {"status": "ok", "last": last}


@router.post("/inbox/unknown-groups/{group_id}/name")
def name_unknown_group(group_id: int, body: NameIn, request: Request) -> dict:
    """Their faces become examples of `name` (as "Someone new" does), then the folders they are in
    are sorted again in a job."""
    if not body.name.strip():
        raise HTTPException(status_code=422, detail="Type a name.")
    registry, jm = request.app.state.registry, request.app.state.job_manager
    gp = gp_store.open_global_db()
    try:
        touched = unknown_faces.name_group(gp, registry, group_id, body.name)
    finally:
        gp.close()
    if touched is None:
        raise HTTPException(status_code=404, detail="Unknown group")
    if not touched:
        return {"status": "ok"}

    def runner(ctx) -> dict:
        from mediamind.core import example_cache
        from mediamind.core.folder_role import is_inbox

        g = gp_store.open_global_db()
        try:
            ids = {lib.id for lib in registry.list()}
            for i, library_id in enumerate(touched):
                lib = registry.get(library_id)
                ctx.report_progress(i, len(touched), "sorting", folder=lib.path if lib else "")
                if lib is None:
                    continue
                conn = open_library_db(lib.root)
                try:
                    for provider_id in [r["provider_id"] for r in conn.execute("SELECT DISTINCT provider_id FROM faces")]:
                        foreign, display = example_cache.foreign_examples(g, provider_id, library_id, ids)
                        teach.apply_teaching(conn, provider_id, foreign, display, inbox=is_inbox(registry, library_id),
                                             memory=score_memory.of(library_id, provider_id))
                finally:
                    conn.close()
            return {"sorted": len(touched)}
        finally:
            g.close()

    job = jm.start(touched[0], "teach-sort", runner)
    return {"status": "started", "job_id": job.id}


@router.post("/inbox/unknown-groups/{group_id}/dismiss")
def dismiss_unknown_group(group_id: int, request: Request) -> dict:
    gp = gp_store.open_global_db()
    try:
        if not unknown_faces.dismiss_group(gp, request.app.state.registry, group_id):
            raise HTTPException(status_code=404, detail="Unknown group")
    finally:
        gp.close()
    return {"status": "ok"}


class GroupsIn(BaseModel):
    others: list[int]


@router.post("/inbox/unknown-groups/{group_id}/merge")
def merge_unknown_groups(group_id: int, body: GroupsIn) -> dict:
    """"Same person": the other groups' faces join this one, which is then asked about as one row."""
    gp = gp_store.open_global_db()
    try:
        if not unknown_faces.merge_groups(gp, group_id, body.others):
            raise HTTPException(status_code=409, detail="One of these was already answered. Refresh and try again.")
    finally:
        gp.close()
    return {"status": "ok"}


class GroupIn(BaseModel):
    other: int


@router.post("/inbox/unknown-groups/{group_id}/apart")
def keep_unknown_groups_apart(group_id: int, body: GroupIn) -> dict:
    """"Not the same person": these two are not suggested together again."""
    gp = gp_store.open_global_db()
    try:
        if not unknown_faces.keep_apart(gp, group_id, body.other):
            raise HTTPException(status_code=409, detail="One of these was already answered. Refresh and try again.")
    finally:
        gp.close()
    return {"status": "ok"}


@router.post("/inbox/needs-home/dismiss")
def dismiss_needs_home(body: NameIn) -> dict:
    """"Not now" on "Choose a home folder for X": not asked again for that name."""
    if not body.name.strip():
        raise HTTPException(status_code=422, detail="A name is needed.")
    gp = gp_store.open_global_db()
    try:
        home_prompts.dismiss(gp, body.name)
    finally:
        gp.close()
    return {"status": "ok"}
