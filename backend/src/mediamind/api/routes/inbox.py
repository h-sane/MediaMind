"""The Suggestions inbox: what the watched folders picked up (docs/WATCHDOG_PLAN.md §5, §8).

  GET  /v1/inbox
  POST /v1/inbox/filed/{id}/undo | /dismiss
  POST /v1/inbox/copies/{id}/keep | /remove          (remove: Recycle Bin, the app asked first)
  POST /v1/inbox/unknown-groups/{id}/name {name} | /dismiss
  POST /v1/inbox/needs-home/dismiss {name}           (the folder itself is set with
       PUT /v1/libraries/{id}/teach/people/{person_id}/primary-location)

"Is this Kestrel?" questions stay on GET /v1/libraries/{id}/pending?arrived=true.
"""

from __future__ import annotations

import csv
import json
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from mediamind.api.routes.pending import ARRIVAL_WINDOW_SECONDS
from mediamind.config import fs_ops_dir
from mediamind.core import home_prompts, placement, safety, unknown_faces
from mediamind.core.arrivals import AUTO_FILE_LABEL
from mediamind.core.faces import teach
from mediamind.core.global_people import execute_undo, plan_undo
from mediamind.core.hashing import hash_file, is_sampled, sampled_hash
from mediamind.store import fingerprints
from mediamind.store import global_people as gp_store
from mediamind.store.db import open_library_db

router = APIRouter(tags=["inbox"])

FILED_WINDOW_SECONDS = 7 * 24 * 3600
MAX_SAMPLES = 6


class NameIn(BaseModel):
    name: str


def _moved_to(manifest_path: str, limit: int) -> list[str]:
    try:
        with open(manifest_path, newline="", encoding="utf-8") as fh:
            return [r["destination"] for r in csv.DictReader(fh) if r.get("action") == "moved"][:limit]
    except OSError:
        return []


def _filed(gp) -> list[dict]:
    rows = gp.execute(
        """SELECT rowid AS id, library_id, person_names, dest_folder, ok_count, manifest_path, started_at
           FROM global_move_actions
           WHERE label = ? AND dry_run = 0 AND undone = 0 AND started_at > ?
             AND rowid NOT IN (SELECT move_id FROM inbox_dismissed)
           ORDER BY started_at DESC""",
        (AUTO_FILE_LABEL, time.time() - FILED_WINDOW_SECONDS)).fetchall()
    return [{"id": r["id"], "library_id": r["library_id"] or "", "person_names": json.loads(r["person_names"] or "[]"),
             "dest_folder": r["dest_folder"], "count": r["ok_count"] or 0,
             "sample_paths": _moved_to(r["manifest_path"], MAX_SAMPLES), "at": r["started_at"],
             "can_undo": bool(r["manifest_path"]) and Path(r["manifest_path"]).is_file()} for r in rows]


def _copies(gp) -> list[dict]:
    return [{"id": r["id"], "kind": r["kind"], "library_id": r["library_id"], "path": r["path"],
             "other_path": r["other_path"], "other_library_id": r["other_library_id"],
             "other_folder": r["other_folder"], "at": r["at"]}
            for r in gp.execute("SELECT * FROM arrival_copies WHERE resolved IS NULL ORDER BY at DESC, id DESC")]


def _recent_arrivals(gp, watched) -> tuple[list[dict], list[dict]]:
    """Group pictures among recent arrivals of each watched folder, waiting for a folder answer,
    and the named people among them who have no home folder yet (one card per name, however
    many folders they arrived in)."""
    primaries, rules, settled = placement.primary_folders(gp), placement.group_rules(gp), placement.settled_groups(gp)
    skip = home_prompts.dismissed(gp)
    groups: list[dict] = []
    homes: dict[str, dict] = {}
    for lib in watched:
        try:
            conn = open_library_db(lib.root)
        except Exception:  # offline: nothing to ask about until it's back
            continue
        try:
            ids = [r["id"] for r in conn.execute(
                "SELECT fi.id FROM files fi JOIN watch_arrivals wa ON wa.path = fi.path WHERE wa.arrived_at > ?",
                (time.time() - ARRIVAL_WINDOW_SECONDS,))]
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
            marks = [str(op.source) for op in plan.ops]
            g.executemany("INSERT OR IGNORE INTO filing_declined (content_hash) "
                          "SELECT content_hash FROM fingerprints WHERE path = ?", [(m,) for m in marks])
            g.commit()
            res = execute_undo(g, plan, on_progress=lambda d, t: ctx.report_progress(d, t, "undoing"),
                               should_cancel=ctx.cancelled, registry=registry)
            return {k: res[k] for k in ("planned", "handled", "ok")}
        finally:
            g.close()

    job = jm.start(row["library_id"] or "", "auto-file-undo", runner)
    return {"status": "started", "job_id": job.id}


@router.post("/inbox/filed/{move_id}/dismiss")
def dismiss_filed(move_id: int) -> dict:
    gp = gp_store.open_global_db()
    try:
        _filed_row(gp, move_id)
        gp.execute("INSERT OR IGNORE INTO inbox_dismissed (move_id) VALUES (?)", (move_id,))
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
    gp.execute("UPDATE arrival_copies SET resolved = ? WHERE id = ?", (how, copy_id))
    gp.commit()


@router.post("/inbox/copies/{copy_id}/keep")
def keep_copy(copy_id: int) -> dict:
    gp = gp_store.open_global_db()
    try:
        _copy_row(gp, copy_id)
        _resolve(gp, copy_id, "kept")
    finally:
        gp.close()
    return {"status": "ok"}


def _has_hash(path: Path, h: str | None, expected_size: int | None) -> bool:
    try:
        size = path.stat().st_size
        if expected_size and size != expected_size:
            return False
        return h is not None and (sampled_hash(path, size) if is_sampled(h) else hash_file(path)) == h
    except OSError:
        return False


def _unchanged(row) -> bool:
    """The arrived file is still the one the copy check saw, and the copy it duplicates is still
    there (an exact copy still identical), so removing it never removes the last one."""
    if not _has_hash(Path(row["path"]), row["content_hash"], row["size"]):
        return False
    other = Path(row["other_path"])
    if row["kind"] == "exact":
        return _has_hash(other, row["content_hash"], row["size"])
    return other.is_file()


@router.post("/inbox/copies/{copy_id}/remove")
def remove_copy(copy_id: int, permanent: bool = False) -> dict:
    """Send the arrived copy to the Recycle Bin, only if it is still the same file the copy check
    saw. Deleted for good only with `permanent`, which the app sends after asking, on a drive with
    no Recycle Bin (where a Recycle Bin request could otherwise delete it for good unasked)."""
    gp = gp_store.open_global_db()
    try:
        row = _copy_row(gp, copy_id)
        if not _unchanged(row):
            raise HTTPException(status_code=409, detail="This file or its other copy changed or is gone since it was checked. "
                                                        "Nothing was removed.")
        if not permanent and not safety.recycle_bin_supported(Path(row["path"])):
            raise HTTPException(status_code=409, detail="This drive has no Recycle Bin. Nothing was removed.")
        report = safety.trash([Path(row["path"])], permanent=permanent,
                              manifest_path=safety.new_manifest_path(fs_ops_dir(), "inbox-remove-copy"))
        if report.errors:
            raise HTTPException(status_code=409, detail=report.errors[0].error or "Could not move it to the Recycle Bin.")
        fingerprints.forget(gp, row["path"])
        _resolve(gp, copy_id, "removed")
    finally:
        gp.close()
    return {"status": "ok"}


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
                ctx.report_progress(i, len(touched), "sorting", lib.name if lib else "")
                if lib is None:
                    continue
                conn = open_library_db(lib.root)
                try:
                    for provider_id in [r["provider_id"] for r in conn.execute("SELECT DISTINCT provider_id FROM faces")]:
                        foreign, display = example_cache.foreign_examples(g, provider_id, library_id, ids)
                        teach.apply_teaching(conn, provider_id, foreign, display, inbox=is_inbox(registry, library_id))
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
