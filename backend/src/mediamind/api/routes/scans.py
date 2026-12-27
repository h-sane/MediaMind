"""Scan job routes: start, poll, cancel."""

from __future__ import annotations

import logging
import time
from contextlib import closing
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from mediamind.api.models import JobSnapshot, RescanIn, ScanIn, job_snapshot
from mediamind.core import copies, downloading, folder_choices, ignored_folders
from mediamind.core.dedupe import DEFAULT_NEAR_THRESHOLD, find_duplicates, group_signature
from mediamind.core.jobs import EXCLUSIVE_JOB_TYPES, JobContext, JobManager
from mediamind.core.libraries import LibraryRegistry
from mediamind.core.scanner import scan_folder
from mediamind.store.db import open_library_db
from mediamind.store.duplicates import get_dismissed_signatures, persist_scan

router = APIRouter(tags=["scans"])
logger = logging.getLogger("mediamind.scans")

# Coarser than JobContext's 0.2s progress-broadcast throttle — logging every
# tick would flood the in-app dev log console on a large scan. This only
# needs to be frequent enough that a user watching the log can tell a scan is
# actually moving, not frozen.
_LOG_INTERVAL_SECONDS = 2.0


def _registry(request: Request) -> LibraryRegistry:
    return request.app.state.registry


def _job_manager(request: Request) -> JobManager:
    return request.app.state.job_manager


_snapshot = job_snapshot


def refuse_ignored(path: str) -> None:
    """A scan of an ignored folder would end at once with nothing found, and not say why."""
    if folder := folder_choices.ignored_at(path):
        raise HTTPException(status_code=409, detail=f"{Path(folder).name} is ignored. Stop ignoring it first.")


# What each kind of scan does, in order, and roughly how long each part takes against the others.
# ponytail: fixed shares; take them from past runs if the bar proves lopsided.
_COPIES_STEPS = [("copies", {"duplicates": 30})]
_PEOPLE_STEPS = [("read", {"scanning": 2, "reading": 3, "hashing": 10}),
                 ("faces", {"detecting": 48, "retrying": 2}),
                 ("sort", {"clustering": 2, "saving": 1, "sorting": 2})]
_DEDUPE_STEPS = [("read", {"scanning": 3, "reading": 7}), ("compare", {"hashing": 90})]


def _planned(steps, runner):
    def run(ctx: JobContext):
        ctx.set_plan(steps)
        return runner(ctx)

    return run


def _make_dedupe_runner(library_root: Path, threshold: int, elsewhere=None, only=None):
    """Return a runner function closed over the library path and threshold. `elsewhere(say)`
    then finds the copies of this folder's files in other folders, telling `say` how far it is.
    `only(root, files)` picks which of the files found are read."""

    def runner(ctx: JobContext) -> dict:
        started_at = time.time()
        ctx.report_progress(0, 0, "scanning")
        logger.info("Dedupe scan: walking %s", library_root)

        last_log = 0.0

        def _throttled_log(msg: str, *args: object) -> None:
            nonlocal last_log
            now = time.monotonic()
            if now - last_log >= _LOG_INTERVAL_SECONDS:
                last_log = now
                logger.info(msg, *args)

        def on_walk(n: int) -> None:
            if ctx.cancelled():
                return
            ctx.report_progress(n, 0, "scanning")
            _throttled_log("Dedupe scan: %d files found so far…", n)

        def on_stat(done: int, total: int) -> None:
            if ctx.cancelled():
                return
            # A real total (not 0) here — the previously-invisible "reading
            # file info" step now shows an actual percentage and ETA instead
            # of a progress bar frozen on the last walk count.
            ctx.report_progress(done, total, "reading")
            _throttled_log("Dedupe scan: read details for %d/%d files…", done, total)

        files = list(
            scan_folder(library_root, on_walk=on_walk, on_stat=on_stat, should_cancel=ctx.cancelled)
        )
        if ctx.cancelled():
            return {}
        if only is not None:
            files = only(library_root, files)

        with closing(open_library_db(library_root)) as known:
            files, arriving = downloading.set_apart(
                library_root, files, known, downloading.shown(ctx), ctx.cancelled)
        if ctx.cancelled():
            return {}

        media_count = sum(1 for f in files if f.is_media)
        logger.info(
            "Dedupe scan: %d files found (%d media) — comparing for duplicates",
            len(files), media_count,
        )

        counts = (0, 0)

        def progress(done: int, total: int) -> None:
            nonlocal counts
            counts = (done, total)
            if not ctx.cancelled():
                ctx.report_progress(done, total, "hashing")
                _throttled_log("Dedupe scan: compared %d/%d files…", done, total)

        # Opened before find_duplicates (not after, as before) so the scan
        # can source per-file hash/phash from the persisted files cache
        # (core.ingest.lookup_file_cache/store_file_cache) instead of
        # unconditionally rehashing — the same connection is then reused
        # below for persist_scan.
        conn = open_library_db(library_root)
        try:
            groups = find_duplicates(
                files,
                near_threshold=threshold,
                progress=progress,
                should_cancel=ctx.cancelled,
                conn=conn,
                library_root=library_root,
            )

            # Distinguish "cancelled" from "no duplicates" — find_duplicates
            # returns [] for both cases, so we must check the cancel flag
            # explicitly here.
            if ctx.cancelled():
                return {}

            # A group the user already reviewed and confirmed via "Save
            # configuration" must not resurface on a rescan unless its
            # membership actually changed (e.g. a new duplicate file joined).
            dismissed = get_dismissed_signatures(conn)
            groups = [
                g for g in groups
                if group_signature([f.identity for f in g.files]) not in dismissed
            ]

            reclaimable = sum(f.size for g in groups for f in g.files if not f.is_best)
            total_files = sum(len(g.files) for g in groups)
            summary = {
                "groups": len(groups),
                "files": total_files,
                "reclaimable_bytes": reclaimable,
                "arriving": len(arriving),
            }

            persist_scan(
                conn,
                scan_id=ctx.job_id,
                groups=groups,
                library_root=library_root,
                started_at=started_at,
                finished_at=time.time(),
                params={"type": "dedupe", "near_threshold": threshold},
                summary=summary,
            )
        finally:
            conn.close()

        logger.info(
            "Dedupe scan complete: %d groups, %d files, %d bytes reclaimable",
            summary["groups"], summary["files"], summary["reclaimable_bytes"],
        )
        if elsewhere is not None:
            try:
                ctx.step("copies elsewhere")
                # The counts are full by now; the line under them says what goes on.
                summary["elsewhere"] = elsewhere(lambda text: ctx.report_progress(*counts, "hashing", detail=text))
                ctx.report_progress(*counts, "hashing", detail="")
            except Exception:  # the folder's own sets are saved and stand
                logger.exception("Dedupe scan: copies in other folders could not be looked for")
        return summary

    return runner


class _DuplicatesStage:
    """The duplicate stage of a people scan, as seen by the dedupe runner: every step reports as
    one "duplicates" phase, and it saves under its own scan id, since the faces stage records
    the job id too and one id for both would clash."""

    def __init__(self, ctx: JobContext) -> None:
        self._ctx = ctx
        self._phase = ""

    @property
    def job_id(self) -> str:
        return f"{self._ctx.job_id}-duplicates"

    def cancelled(self) -> bool:
        return self._ctx.cancelled()

    def report_progress(self, done: int, total: int, phase: str = "", detail: str | None = None,
                        stats: dict | None = None) -> None:
        # Only the comparing step has a meaningful total; listing shows as "starting".
        self._ctx.report_progress(done, total if phase == "hashing" else 0, "duplicates", detail=detail)
        if phase and phase != self._phase:
            self._phase = phase
            self.step(f"copies: {phase}")

    def step(self, name: str) -> None:
        self._ctx.step(name)


def _duplicates_then_faces(dedupe_runner, faces_runner):
    """One job: find duplicate files, then scan for people. A failed duplicate check is
    reported in the result and never stops the people scan."""

    def runner(ctx: JobContext) -> dict:
        try:
            duplicates = dedupe_runner(_DuplicatesStage(ctx))
        except Exception as e:  # noqa: BLE001 — the people scan must still run
            logger.exception("Duplicate stage of a people scan failed")
            duplicates = {"error": str(e)}
        if ctx.cancelled():
            return {}
        return {**(faces_runner(ctx) or {}), "duplicates": duplicates}

    return runner


def build_scan_runner(app_state, lib, scan_type: str, near_threshold: int = DEFAULT_NEAR_THRESHOLD,
                      provider_id: str | None = None, with_duplicates: bool = False, watching: bool = False):
    """Build a scan runner for a library, or return None if it can't run. `watching`: the scan
    that starts with a watch, which leaves new files alone where the watch does.

    Shared by the manual scan route and the Phase-8 auto-scan watcher
    (core/watcher.py) so both go through one runner-construction path. Returns
    None for "faces" when no provider is installed (the route turns that into a
    422; the watcher just skips faces). Raises ValueError for an unknown type.
    """
    elsewhere = lambda say: copies.record_folder(app_state.registry, lib.id, say)
    only = ignored_folders.not_left_out if watching else None
    if scan_type == "dedupe":
        return _planned(_DEDUPE_STEPS, _make_dedupe_runner(Path(lib.path), near_threshold, elsewhere, only))
    if scan_type == "faces":
        from mediamind.core.faces.scan import make_face_scan_runner
        from mediamind.core.faces.teach import apply_in_registry

        pm = app_state.providers
        if provider_id:
            entry = pm.get_entry(provider_id)
        else:
            entry = pm.default_entry(app_state.settings.active_provider_id)
        if entry is None or not pm.is_installed(entry.id):
            return None
        faces = make_face_scan_runner(
            Path(lib.path),
            lambda: pm.create(entry.id),
            entry.id,
            eps=entry.cluster_eps,
            pending_for_named=True,
            only=only,
            teach_after=lambda conn: apply_in_registry(app_state.registry, lib.id, conn, entry.id,
                                                   refresher=getattr(app_state, "example_refresher", None)),
        )
        if with_duplicates:
            return _planned(_COPIES_STEPS + _PEOPLE_STEPS,
                            _duplicates_then_faces(_make_dedupe_runner(Path(lib.path), near_threshold, elsewhere, only), faces))
        return _planned(_PEOPLE_STEPS, faces)
    raise ValueError(f"Unknown scan type '{scan_type}'")


_RESCAN_STEPS = [("faces", {"detecting": 90, "retrying": 5}), ("sort", {"sorting": 5})]


def build_rescan_runner(app_state, lib, paths: list[str], by_hand: bool = False):
    """Look for faces again in these files (library-relative); None when no model is installed."""
    from mediamind.core.faces.rescan import make_rescan_runner
    from mediamind.core.faces.teach import apply_in_registry

    pm = app_state.providers
    entry = pm.default_entry(app_state.settings.active_provider_id)
    if entry is None or not pm.is_installed(entry.id):
        return None
    return _planned(_RESCAN_STEPS, make_rescan_runner(
        Path(lib.path), paths, lambda: pm.create(entry.id), entry.id,
        teach_after=lambda conn: apply_in_registry(app_state.registry, lib.id, conn, entry.id,
                                                   refresher=getattr(app_state, "example_refresher", None)),
        restore_ignored=by_hand, thorough=by_hand))


@router.post("/libraries/{library_id}/scans/files", response_model=JobSnapshot, status_code=202)
def rescan_files(library_id: str, body: RescanIn, request: Request):
    """Look for faces again in some of this folder's files: those named, or with no `paths` every
    picture and video the scan never got through."""
    from mediamind.core.faces.rescan import not_scanned

    lib = _registry(request).get(library_id)
    if lib is None:
        raise HTTPException(status_code=404, detail="Unknown library")
    jm = _job_manager(request)
    if jm.running_for(library_id, "faces") is not None:
        raise HTTPException(status_code=409, detail="A faces scan is already running for this library")
    blocking = jm.running_for(library_id)
    if blocking is not None and blocking.type in EXCLUSIVE_JOB_TYPES:
        raise HTTPException(status_code=409, detail=f"A {blocking.type} operation is in progress — wait for it to finish")
    conn = open_library_db(Path(lib.path))
    try:
        if body.paths is None:
            paths = not_scanned(conn, body.under)
        else:
            known = {r["path"] for r in conn.execute("SELECT path FROM files")}
            paths = [p for p in dict.fromkeys(body.paths) if p in known]
    finally:
        conn.close()
    if not paths:
        raise HTTPException(status_code=404, detail="None of these files are in this folder's index any more.")
    runner = build_rescan_runner(request.app.state, lib, paths, by_hand=bool(body.paths))
    if runner is None:
        raise HTTPException(status_code=422, detail="No face recognition provider installed — download one first")
    return _snapshot(jm.start(library_id, "faces", runner, where=Path(lib.path)))


@router.post("/libraries/{library_id}/scans", response_model=JobSnapshot, status_code=202)
def start_scan(library_id: str, body: ScanIn, request: Request):
    lib = _registry(request).get(library_id)
    if lib is None:
        raise HTTPException(status_code=404, detail="Unknown library")

    refuse_ignored(lib.path)
    jm = _job_manager(request)
    # Same-type guard only: a dedupe scan and a face scan are independent
    # (disjoint DB tables, read-only filesystem walks) and may run
    # concurrently; two scans of the same type may not.
    if jm.running_for(library_id, body.type) is not None:
        raise HTTPException(
            status_code=409,
            detail=f"A {body.type} scan is already running for this library",
        )
    # An exclusive-write job (organize/merge/materialize/dedupe-execute) must
    # never overlap a scan in either direction — see EXCLUSIVE_JOB_TYPES.
    blocking = jm.running_for(library_id)
    if blocking is not None and blocking.type in EXCLUSIVE_JOB_TYPES:
        raise HTTPException(
            status_code=409,
            detail=f"A {blocking.type} operation is in progress — wait for it to finish",
        )

    try:
        runner = build_scan_runner(
            request.app.state, lib, body.type, body.near_threshold, body.provider_id, body.with_duplicates,
            watching=body.watching,
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    if runner is None:
        raise HTTPException(
            status_code=422,
            detail="No face recognition provider installed — download one first",
        )

    job = jm.start(library_id, body.type, runner, where=Path(lib.path))
    return _snapshot(job)


@router.get("/libraries/{library_id}/scans/running", response_model=JobSnapshot)
def running_scan(library_id: str, request: Request, type: str = "dedupe"):
    """The scan of this type running (or queued) for the library, so a page opened while it runs
    follows it instead of starting a second one. 404 when there is none."""
    if _registry(request).get(library_id) is None:
        raise HTTPException(status_code=404, detail="Unknown library")
    job = _job_manager(request).running_for(library_id, type)
    if job is None:
        raise HTTPException(status_code=404, detail="No scan running")
    return _snapshot(job)


@router.get("/libraries/{library_id}/scans/{job_id}", response_model=JobSnapshot)
def get_scan(library_id: str, job_id: str, request: Request):
    if _registry(request).get(library_id) is None:
        raise HTTPException(status_code=404, detail="Unknown library")
    job = _job_manager(request).get(job_id)
    if job is None or job.library_id != library_id:
        raise HTTPException(status_code=404, detail="Unknown scan")
    return _snapshot(job)


@router.delete("/libraries/{library_id}/scans/{job_id}", status_code=202)
def cancel_scan(library_id: str, job_id: str, request: Request):
    if _registry(request).get(library_id) is None:
        raise HTTPException(status_code=404, detail="Unknown library")
    job = _job_manager(request).get(job_id)
    if job is None or job.library_id != library_id:
        raise HTTPException(status_code=404, detail="Unknown scan")
    _job_manager(request).cancel(job_id)
    return {"status": "cancelling"}
