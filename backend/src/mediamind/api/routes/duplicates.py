"""Duplicate review routes: list groups, set resolutions, execute, thumbnail.

Safety-critical section — every function that touches user files goes through
safety.trash() and the manifest system. Read the inline safety comments before
editing the execute endpoint.
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
from pathlib import Path
from typing import Callable

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from mediamind.api.models import (
    job_snapshot,
    ConfirmOut,
    DuplicateFileOut,
    DuplicateGroupOut,
    DuplicatesOut,
    DuplicatesSummary,
    ExecuteIn,
    ExecuteJobIn,
    ExecutionReportOut,
    JobSnapshot,
    ManifestEntryOut,
    ResetConfigOut,
    ResolutionsIn,
)
from mediamind.config import library_data_dir
from mediamind.core import copies, copy_sets, keeper
from mediamind.core.dedupe import group_signature
from mediamind.core.file_claims import claim
from mediamind.core.jobs import JobContext, JobManager
from mediamind.core.reachability import is_root_reachable
from mediamind.core.libraries import LibraryRegistry
from mediamind.core.safety import ExecutionReport, new_manifest_path, recycle_bin_supported, trash
from mediamind.store.db import open_library_db, when_free
from mediamind.store.duplicates import (
    StoredScan,
    add_dismissals,
    clear_dismissals,
    dismiss_group,
    get_members_left,
    get_trash_set,
    load_scan,
    mark_groups_ignored,
    mark_members_trashed,
    unignore_all_groups,
    upsert_resolution,
)

router = APIRouter(tags=["duplicates"])
logger = logging.getLogger(__name__)

# Max per-file error entries embedded directly in a job's result payload —
# broadcast over the WS to every connected client on completion, so this
# stays small even for a batch of thousands of files. Full detail always
# lives in the manifest CSV (`result["manifest_path"]`).
_MAX_RESULT_ERRORS = 50


def _registry(request: Request) -> LibraryRegistry:
    return request.app.state.registry


def _job_manager(request: Request) -> JobManager:
    return request.app.state.job_manager


def _get_library_and_root(request: Request, library_id: str) -> tuple:
    lib = _registry(request).get(library_id)
    if lib is None:
        raise HTTPException(status_code=404, detail="Unknown library")
    return lib, Path(lib.path)


def _open_library_db(library_root: Path):
    return open_library_db(library_root)


_snapshot = job_snapshot


# ---------------------------------------------------------------------------
# List duplicates
# ---------------------------------------------------------------------------

@router.get("/libraries/{library_id}/duplicates", response_model=DuplicatesOut)
def list_duplicates(library_id: str, request: Request, under: str | None = None, known: str | None = None):
    """The sets still to decide. Every copy of a file is in one set, those in other folders too
    (core/copy_sets.py): such a set is answered through /duplicates/sets/remove and /keep. Its id is
    the folder's own set's, or below zero when it has none. Only files that are there are listed;
    one on a drive that is away is listed with state "offline".
    `known`: the `version` of an earlier answer; when nothing changed since, the answer is only
    `unchanged`, so an open page can ask every few seconds."""
    _, library_root = _get_library_and_root(request, library_id)
    out = folder_duplicates(_registry(request), library_id, library_root, under)
    if known is not None and known == out.version:
        return out.model_copy(update={"unchanged": True, "groups": []})
    return out


def _scan_of(library_root: Path, under: str | None) -> tuple[StoredScan | None, bool]:
    conn = _open_library_db(library_root)
    try:
        scan = load_scan(conn)
        prefix = under.strip("/").replace("\\", "/") if under else ""
        if scan is None or not prefix:
            return scan, True
        # Every file a check reads gets a files row (core.ingest.store_file_cache).
        return scan, conn.execute(
            r"SELECT 1 FROM files WHERE replace(path, '\', '/') LIKE ? ESCAPE '!' LIMIT 1",
            (prefix.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "/%",),
        ).fetchone() is not None
    finally:
        conn.close()


def own_sets(scan: StoredScan, library_root: Path, presence: copies.Presence) -> list[DuplicateGroupOut]:
    """The folder's own sets as the page shows them. A file deleted or moved since the check is left
    out (the check's record of it stays), and a set down to one file is over."""
    groups = []
    for g in scan.groups:
        files = []
        for m in g.files:
            # Already-executed files are gone from disk: a re-click on one would only report
            # a confusing "already deleted" error.
            if m.resolution == "trashed":
                continue
            state = presence.state(str(library_root / m.path))
            if state != copies.GONE:
                files.append(DuplicateFileOut(
                    id=m.id, path=m.path, size=m.size, mtime=m.mtime, kind=m.kind, width=m.width, height=m.height,
                    suggested_keep=m.suggested_keep, resolution=m.resolution, state=state))
        if len(files) >= 2:
            groups.append(DuplicateGroupOut(id=g.id, match=g.match, files=files))
    return groups


def _side_out(side: copies.Side, pair: copies.Pair, number: int, library_root: str) -> DuplicateFileOut:
    return DuplicateFileOut(
        id=-number, path=copies.relative(side.path, library_root) if side.inside else side.path,
        size=side.size, mtime=side.mtime, kind=side.kind, width=side.width, height=side.height,
        suggested_keep=False, resolution=None, state=side.state, pair=pair.id, side="new" if side is pair.new else "there",
        folder=None if side.inside else pair.other_folder, recycle_bin=side.recycle_bin)


def _with_other_folders(own: list[DuplicateGroupOut], pairs: list[copies.Pair], library_root: str) -> list[DuplicateGroupOut]:
    """The folder's own sets, and every file with copies in other folders as one set with all of them."""
    absolute = lambda f: f.path if f.folder is not None else str(Path(library_root) / f.path)
    by_id = {g.id: g for g in own}
    sets, taken = copy_sets.merged({g.id: (g.match, [absolute(f) for f in g.files]) for g in own}, pairs)
    groups = [g for g in own if g.id not in taken]
    for s in sets:
        files = list(by_id[s.own_id].files) if s.own_id is not None else []
        pair_of = {side.path: p for p in s.pairs for side in (p.new, p.there)}
        for side in s.inside.values():
            files.append(_side_out(side, pair_of[side.path], len(files) + 1, library_root))
        for side, pair in s.outside.values():
            files.append(_side_out(side, pair, len(files) + 1, library_root))
        groups.append(DuplicateGroupOut(id=s.own_id if s.own_id is not None else -min(p.id for p in s.pairs),
                                        match=s.match, files=files))
    return groups


def _suggest(groups: list[DuplicateGroupOut], registry, library_root: str) -> None:
    """The copy to keep, by one rule for every set (core/keeper.py). A set the user began to answer
    keeps its answer. A video's size in pixels and length come from its fingerprint."""
    rank = copies.settled(registry)
    videos = copies.video_facts(registry.list())
    for g in groups:
        candidates = []
        for f in g.files:
            path = f.path if f.folder is not None else str(Path(library_root) / f.path)
            width, height, seconds = videos.get(os.path.normcase(path), (0, 0, 0.0))[:3]
            f.width, f.height = f.width or width, f.height or height
            candidates.append(keeper.Candidate(path, f.width * f.height, f.size, f.mtime, seconds))
        if any(f.resolution for f in g.files):
            continue
        best = keeper.choose(candidates, rank)
        for i, f in enumerate(g.files):
            f.suggested_keep = i == best


def folder_duplicates(registry, library_id: str, library_root: Path, under: str | None = None) -> DuplicatesOut:
    from mediamind.core import whos_who_cache as ww

    # What was found is kept until the index changes; whether each file is there is asked every time,
    # since a file deleted in Explorer or a drive plugged in changes no index.
    scan, checked_here = ww.memo(("duplicates", library_id, str(library_root), under), lambda: _scan_of(library_root, under))
    if scan is None:
        raise HTTPException(status_code=404, detail="No duplicate scan found — run a scan first")
    presence = copies.Presence(registry.list())
    groups = own_sets(scan, library_root, presence)
    groups = _with_other_folders(groups, copies.pairs(registry, str(library_root), presence), str(library_root))
    _suggest(groups, registry, str(library_root))

    out = DuplicatesOut(
        scan_id=scan.id,
        scanned_at=scan.scanned_at,
        summary=DuplicatesSummary(
            groups=len(groups),
            files=sum(len(g.files) for g in groups),
            reclaimable_bytes=sum(f.size for g in groups for f in g.files if not f.suggested_keep),
        ),
        groups=groups,
        checked_here=checked_here,
    )
    out.version = hashlib.sha1(out.model_dump_json().encode("utf-8")).hexdigest()
    return out


# ---------------------------------------------------------------------------
# Recycle Bin support check (B7 — pre-emptive, so the delete confirm dialog
# never has to try-then-fall-back)
# ---------------------------------------------------------------------------

@router.get("/libraries/{library_id}/duplicates/recycle-bin-check")
def recycle_bin_check(library_id: str, request: Request):
    """Whether the library's drive supports the Recycle Bin, checked once for
    the library root — every execute_duplicates() target is `library_root /
    rel` (see below), so all trash targets share the root's volume."""
    _, library_root = _get_library_and_root(request, library_id)
    return {"recycle_bin_supported": recycle_bin_supported(library_root)}


# ---------------------------------------------------------------------------
# Set resolutions
# ---------------------------------------------------------------------------

@router.post("/libraries/{library_id}/duplicates/resolutions")
def set_resolutions(library_id: str, body: ResolutionsIn, request: Request):
    _, library_root = _get_library_and_root(request, library_id)

    valid_actions = {"keep", "trash"}
    for item in body.resolutions:
        if item.action not in valid_actions:
            raise HTTPException(status_code=422, detail=f"Invalid action '{item.action}'")

    conn = _open_library_db(library_root)
    try:
        updated = 0
        for item in body.resolutions:
            if upsert_resolution(conn, item.file_id, item.action):
                updated += 1
    finally:
        conn.close()

    return {"updated": updated}


# ---------------------------------------------------------------------------
# Confirm (Save configuration — dismiss reviewed groups across rescans)
# ---------------------------------------------------------------------------

@router.post("/libraries/{library_id}/duplicates/confirm", response_model=ConfirmOut)
def confirm_duplicates(library_id: str, request: Request):
    """Record every fully-reviewed group's member signature so a future
    rescan of this library won't surface it again, unless its membership
    changes (see core.dedupe.group_signature and routes/scans.py's dedupe
    runner, which filters against these signatures)."""
    running = _job_manager(request).blocking_for(library_id)
    if running:
        raise HTTPException(
            status_code=409,
            detail=f"A {running.type} scan is still running — wait for it to finish",
        )

    _, library_root = _get_library_and_root(request, library_id)
    conn = _open_library_db(library_root)
    try:
        scan = load_scan(conn)
        if scan is None:
            raise HTTPException(status_code=404, detail="No duplicate scan found — run a scan first")

        dismissal_rows: list[tuple[str, str, int]] = []
        group_ids: list[int] = []
        skipped_pending = 0

        for g in scan.groups:
            pending = [m for m in g.files if m.resolution == "trash"]
            if pending:
                # Unexecuted deletions — those files are still on disk, so
                # dismissing now would either be undone by the next scan or
                # wrongly hide files the user meant to delete. Execute first.
                skipped_pending += 1
                continue

            survivors = [m for m in g.files if m.resolution != "trashed"]
            if len(survivors) < 2:
                continue  # already resolved down to a single keeper

            sig = group_signature([m.content_hash for m in survivors])
            dismissal_rows.append((sig, g.match, len(survivors)))
            group_ids.append(g.id)

        add_dismissals(conn, dismissal_rows)
        mark_groups_ignored(conn, group_ids)
    finally:
        conn.close()

    return ConfirmOut(confirmed_groups=len(group_ids), skipped_pending=skipped_pending)


@router.post("/libraries/{library_id}/duplicates/groups/{group_id}/dismiss")
def dismiss_duplicate_group(library_id: str, group_id: int, request: Request):
    """"Not duplicates" for one group: hidden now, and not shown again after a rescan
    unless its members change (same signature mechanism as /confirm)."""
    _, library_root = _get_library_and_root(request, library_id)
    conn = _open_library_db(library_root)
    try:
        found = dismiss_group(conn, group_id)
    finally:
        conn.close()
    if not found:
        raise HTTPException(status_code=404, detail="Unknown duplicate group")
    return {"ok": True}


# ---------------------------------------------------------------------------
# Sets with a copy in another folder (core/copy_sets.py)
# ---------------------------------------------------------------------------

class SetFileIn(BaseModel):
    path: str  # absolute
    size: int  # size and mtime as the page showed them: a file that changed since is left alone
    mtime: float = 0.0
    permanent: bool = False  # its drive has no Recycle Bin and the user agreed to delete it for good


class SetAnswerIn(BaseModel):
    id: int  # only named back in the result
    keep: list[SetFileIn] = []
    remove: list[SetFileIn]


class SetAnswersIn(BaseModel):
    sets: list[SetAnswerIn]


class KeepSetIn(BaseModel):
    paths: list[str]


@router.post("/libraries/{library_id}/duplicates/sets/remove", status_code=202)
def remove_from_sets(library_id: str, body: SetAnswersIn, request: Request) -> dict:
    """Remove the copies not kept, in a job. Each set is checked against the files as they are now;
    one that fails keeps all its files and is reported, the rest go on."""
    _, library_root = _get_library_and_root(request, library_id)
    if not body.sets:
        raise HTTPException(status_code=422, detail="No sets given.")
    target = lambda f: copy_sets.Target(f.path, f.size, f.mtime, f.permanent)
    roots = [lib.path for lib in request.app.state.registry.list()]

    def runner(ctx: JobContext) -> dict:
        removed, skipped = 0, []
        for i, s in enumerate(body.sets):
            if ctx.cancelled():
                break
            first = Path(s.remove[0].path) if s.remove else library_root
            ctx.report_progress(i, len(body.sets), "removing", first.name, folder=str(first.parent if s.remove else first))
            try:
                removed += copy_sets.remove(library_root, [target(f) for f in s.keep], [target(f) for f in s.remove], roots)
            except copy_sets.Refused as e:
                logger.warning("copies: set %s not removed: %s", s.id, e)
                skipped.append({"id": s.id, "reason": str(e)})
            except Exception as e:  # one bad set never stops the rest
                logger.exception("copies: set %s not removed", s.id)
                skipped.append({"id": s.id, "reason": str(e)})
        ctx.report_progress(len(body.sets), len(body.sets), "removing")
        return {"planned": len(body.sets), "removed": removed, "skipped": skipped}

    job = _job_manager(request).start(library_id, "inbox-remove-copies", runner)
    return {"status": "started", "job_id": job.id}


@router.post("/libraries/{library_id}/duplicates/sets/keep")
def keep_set(library_id: str, body: KeepSetIn, request: Request) -> dict:
    """"Not duplicates" for a set with a copy in another folder: not shown together again."""
    _, library_root = _get_library_and_root(request, library_id)
    copy_sets.keep(library_root, body.paths)
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Reset configuration (undo every "Save configuration" for this library)
# ---------------------------------------------------------------------------

@router.delete("/libraries/{library_id}/duplicates/dismissals", response_model=ResetConfigOut)
def reset_dismissals(library_id: str, request: Request):
    """Clear every dismissal signature recorded via confirm_duplicates() and
    un-hide the groups they were hiding, so a user who saved the wrong
    configuration (or just wants a clean slate) can start review over —
    takes effect immediately, no rescan required."""
    running = _job_manager(request).blocking_for(library_id)
    if running:
        raise HTTPException(
            status_code=409,
            detail=f"A {running.type} scan is still running — wait for it to finish",
        )

    _, library_root = _get_library_and_root(request, library_id)
    conn = _open_library_db(library_root)
    try:
        cleared = clear_dismissals(conn)
        restored = unignore_all_groups(conn)
    finally:
        conn.close()

    return ResetConfigOut(cleared_dismissals=cleared, restored_groups=restored)


# ---------------------------------------------------------------------------
# Execute (dry-run + real) — shared stat-check-then-trash logic
# ---------------------------------------------------------------------------

def _keeper_unreadable(library_root: Path, members: list, going: set[int]) -> set[int]:
    """Those of `going` whose set keeps a copy, but none that can be read right now. A set that goes
    whole is the user's choice, and one whose other files are gone has no copy left to wait for."""
    kept: dict[int, list[str]] = {}
    for r in members:
        if r["id"] not in going and r["resolution"] != "trashed":
            kept.setdefault(r["group_id"], []).append(r["path"])

    def unreadable(paths: list[str]) -> bool:
        busy = False
        for p in paths:
            try:
                (library_root / p).stat()
                return False
            except FileNotFoundError:
                continue
            except OSError:
                busy = True
        return busy

    sets = {r["group_id"] for r in members if r["id"] in going}
    held = {g for g in sets if unreadable(kept.get(g, []))}
    return {r["id"] for r in members if r["id"] in going and r["group_id"] in held}


def _run_trash(
    library_root: Path,
    member_ids: list[int],
    rel_paths: list[str],
    dry_run: bool,
    permanent: bool,
    on_progress: Callable[[int, int], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> tuple[ExecutionReport, list[int], list[ManifestEntryOut], list[tuple[int, Path]]]:
    """Stat-check each target then trash the ones that are actually reachable.

    Returns (report, skipped_ids, skip_entries, attempted) — `attempted` is
    the (member_id, abs_path) pairs actually handed to `trash()`, which
    callers need to work out which ids really got trashed vs. errored.
    A file whose size or date differ from what the duplicate check saw is not the one the user
    reviewed, and is left alone. Only reads the DB; callers persist results themselves.
    """
    paths_to_trash: list[Path] = []
    attempted: list[tuple[int, Path]] = []
    skipped_ids: list[int] = []
    skip_entries: list[ManifestEntryOut] = []

    conn = _open_library_db(library_root)
    try:
        members = conn.execute("SELECT id, group_id, path, size, mtime, resolution FROM duplicate_members").fetchall()
    finally:
        conn.close()
    seen = {r["id"]: (r["size"], r["mtime"]) for r in members}
    held = _keeper_unreadable(library_root, members, set(member_ids))

    for mid, rel in zip(member_ids, rel_paths):
        abs_path = library_root / rel
        if mid in held:
            skipped_ids.append(mid)
            skip_entries.append(ManifestEntryOut(
                source=str(abs_path),
                action="error",
                destination="",
                error="the copy you keep can't be read right now, so this one was kept too. Try again in a moment",
            ))
            continue
        try:
            stat = abs_path.stat()
        except OSError:
            # Vanished or inaccessible — skip with an error entry, never trash blind.
            skipped_ids.append(mid)
            skip_entries.append(ManifestEntryOut(
                source=str(abs_path),
                action="error",
                destination="",
                error="file not found or inaccessible at execute time",
            ))
            continue
        size, mtime = seen.get(mid, (None, None))
        # 2 s: FAT drives round file times that far.
        if (size is not None and stat.st_size != size) or (mtime is not None and abs(stat.st_mtime - mtime) > 2.0):
            skipped_ids.append(mid)
            skip_entries.append(ManifestEntryOut(
                source=str(abs_path),
                action="error",
                destination="",
                error="changed since the duplicate check, so it was kept. Run the check again",
            ))
            continue
        paths_to_trash.append(abs_path)
        attempted.append((mid, abs_path))

    data_dir = library_data_dir(library_root)
    manifest_path = new_manifest_path(data_dir, "dedupe")
    report = trash(
        paths_to_trash,
        manifest_path=manifest_path,
        dry_run=dry_run,
        permanent=permanent,
        on_progress=on_progress,
        should_cancel=should_cancel,
    )
    return report, skipped_ids, skip_entries, attempted


def _trashed_ids(report: ExecutionReport, attempted: list[tuple[int, Path]]) -> list[int]:
    """Which attempted member ids actually got trashed/deleted — checked
    against report.entries directly so this is correct whether the batch ran
    to completion, hit per-file errors, or was cancelled partway through
    (paths never reached by `trash()` just have no entry at all)."""
    success_paths = {e.source for e in report.entries if e.action in ("trashed", "deleted")}
    return [mid for mid, p in attempted if str(p) in success_paths]


@router.post("/libraries/{library_id}/duplicates/execute", response_model=ExecutionReportOut)
def execute_duplicates(library_id: str, body: ExecuteIn, request: Request):
    running = _job_manager(request).blocking_for(library_id)
    if running:
        raise HTTPException(
            status_code=409,
            detail=f"A {running.type} scan is still running — wait for it to finish",
        )

    _, library_root = _get_library_and_root(request, library_id)
    conn = _open_library_db(library_root)
    try:
        trash_set = get_trash_set(conn)
        member_ids = [mid for mid, _ in trash_set]
        rel_paths = [rp for _, rp in trash_set]

        # Safety check: expected count guards against a stale UI trashing more
        # than the user approved (Fable plan §2.4, safety rule 6).
        if len(member_ids) != body.expected_trash_count:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Expected {body.expected_trash_count} files to trash but "
                    f"server has {len(member_ids)}. Refresh and re-confirm."
                ),
            )

        report, skipped_ids, skip_entries, attempted = _run_trash(
            library_root, member_ids, rel_paths, body.dry_run, body.permanent,
        )

        if not body.dry_run:
            mark_members_trashed(conn, _trashed_ids(report, attempted))

    finally:
        conn.close()

    all_entries = skip_entries + [
        ManifestEntryOut(source=e.source, action=e.action, destination=e.destination, error=e.error)
        for e in report.entries
    ]

    return ExecutionReportOut(
        planned=report.planned + len(skipped_ids),
        handled=report.handled,
        ok=report.ok and not skipped_ids,
        dry_run=body.dry_run,
        manifest_path=str(report.manifest_path) if report.manifest_path else None,
        entries=all_entries,
    )


# ---------------------------------------------------------------------------
# Execute as a background job (real deletion only) — the same real-delete
# work as execute_duplicates(dry_run=False), but run on a JobManager thread
# so a large batch (hundreds of files, minutes of send2trash calls) never
# blocks the request/UI. /execute above stays synchronous and unchanged for
# dry-run previews and the legacy DedupeReview screen.
# ---------------------------------------------------------------------------

def _make_execute_runner(
    library_root: Path, member_ids: list[int], rel_paths: list[str], permanent: bool
) -> Callable[[JobContext], dict]:
    def runner(ctx: JobContext) -> dict:
        ctx.report_progress(0, len(member_ids), "checking")

        with claim(library_root / rel for rel in rel_paths):
            report, skipped_ids, skip_entries, attempted = _run_trash(
                library_root, member_ids, rel_paths, dry_run=False, permanent=permanent,
                on_progress=lambda done, total: ctx.report_progress(done, total, "deleting"),
                should_cancel=ctx.cancelled,
            )

        conn = _open_library_db(library_root)
        try:
            # The files are gone by now: a busy index makes this wait, never fail.
            when_free(conn, lambda: mark_members_trashed(conn, _trashed_ids(report, attempted)))
        finally:
            conn.close()

        errors = skip_entries + [e for e in report.entries if e.action == "error"]
        network_only = len(errors) > 0 and all(
            "network or virtual drive" in e.error for e in errors
        )

        return {
            "planned": report.planned + len(skipped_ids),
            "handled": report.handled,
            "ok": report.ok and not skipped_ids,
            "manifest_path": str(report.manifest_path) if report.manifest_path else None,
            "permanent": permanent,
            "error_count": len(errors),
            "network_errors_only": network_only,
            "errors": [
                {"source": e.source, "error": e.error} for e in errors[:_MAX_RESULT_ERRORS]
            ],
        }

    return runner


@router.post(
    "/libraries/{library_id}/duplicates/execute-job",
    response_model=JobSnapshot,
    status_code=202,
)
def start_execute_job(library_id: str, body: ExecuteJobIn, request: Request):
    """With `file_ids`, exactly those files go, and the job holds only them, so it never waits for
    other work in the folder. Without, every file marked "trash" goes, once the folder is free."""
    jm = _job_manager(request)
    if body.file_ids is not None:
        _, library_root = _get_library_and_root(request, library_id)
        conn = _open_library_db(library_root)
        try:
            chosen = get_members_left(conn, body.file_ids)
        finally:
            conn.close()
        if not chosen or not len(chosen) == len(set(body.file_ids)) == body.expected_trash_count:
            raise HTTPException(status_code=409, detail="These copies were checked again in the meantime. Nothing was removed; reload the page.")
        runner = _make_execute_runner(library_root, [mid for mid, _ in chosen], [rel for _, rel in chosen], body.permanent)
        return _snapshot(jm.start(library_id, "inbox-remove-copies", runner))

    running = jm.blocking_for(library_id)
    if running:
        raise HTTPException(
            status_code=409,
            detail=f"A {running.type} job is still running — wait for it to finish",
        )

    _, library_root = _get_library_and_root(request, library_id)
    conn = _open_library_db(library_root)
    try:
        trash_set = get_trash_set(conn)
    finally:
        conn.close()
    member_ids = [mid for mid, _ in trash_set]
    rel_paths = [rp for _, rp in trash_set]

    if len(member_ids) != body.expected_trash_count:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Expected {body.expected_trash_count} files to trash but "
                f"server has {len(member_ids)}. Refresh and re-confirm."
            ),
        )

    runner = _make_execute_runner(library_root, member_ids, rel_paths, body.permanent)
    job = jm.start(library_id, "dedupe-execute", runner)
    return _snapshot(job)


# ---------------------------------------------------------------------------
# Thumbnail (B7)
# ---------------------------------------------------------------------------

@router.get("/libraries/{library_id}/duplicates/files/{member_id}/thumbnail")
def get_thumbnail(
    library_id: str,
    member_id: int,
    request: Request,
    size: int = Query(default=256, ge=64, le=1024),
):
    """Return a JPEG thumbnail for a duplicate_members row.

    Keyed by row id (not by path) so the endpoint cannot be used to read
    arbitrary files — only files that were part of a dedupe scan are accessible.
    Delegates to `core.thumbnails.media_thumbnail_jpeg`, the same decode chain
    Explorer's own file thumbnails use, so video/GIF duplicates (not just
    images) get a real preview frame instead of a permanent blank tile.
    """
    _, library_root = _get_library_and_root(request, library_id)
    conn = _open_library_db(library_root)
    try:
        row = conn.execute(
            "SELECT path, kind, content_hash FROM duplicate_members WHERE id = ?", (member_id,)
        ).fetchone()
    finally:
        conn.close()

    if row is None:
        raise HTTPException(status_code=404, detail="Unknown file id")

    abs_path = library_root / row["path"]

    return thumbnail_response(abs_path, row["kind"] or "image", size, row["content_hash"])


def thumbnail_response(path: Path, kind: str, size: int, content_hash: str | None) -> StreamingResponse:
    """The preview, or why there is none: 404 the file is gone, 503 its drive is away, 504 its drive
    is too busy to answer, 422 it is there but can't be read as a picture or video."""
    from mediamind.core.thumbnails import media_thumbnail_jpeg

    jpeg_bytes = media_thumbnail_jpeg(path, kind, size, content_hash=content_hash)
    if jpeg_bytes is None:
        state = copies.Presence(LibraryRegistry().list()).state(str(path))
        if state == copies.GONE:
            raise HTTPException(status_code=404, detail="The file is no longer there")
        if state == copies.OFFLINE:
            raise HTTPException(status_code=503, detail="The file's drive is not connected")
        if not is_root_reachable(path.parent):  # never tried: the page asks again
            raise HTTPException(status_code=504, detail="The file's drive is busy")
        raise HTTPException(status_code=422, detail="Cannot decode file")

    # Same reasoning as the /fs thumbnail: let the browser reuse tiles across
    # scroll-recycle instead of re-requesting. Bounded (not immutable) because a
    # rescan can reassign member_id to a different file.
    return StreamingResponse(
        io.BytesIO(jpeg_bytes),
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=3600"},
    )
