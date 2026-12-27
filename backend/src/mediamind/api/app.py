"""FastAPI application factory."""

from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Query, Request, WebSocket
from fastapi.responses import JSONResponse

from mediamind import __version__
from mediamind.api.security import TOKEN_HEADER, TokenAuthMiddleware
from mediamind.api.ws import ConnectionManager
from mediamind.config import browse_index_db_path, discovery_db_path, folder_stats_db_path, journals_dir, models_dir
from mediamind.logging_setup import attach_websocket_handler, detach_websocket_handler, watch_loop
from mediamind.core.folder_stats import FolderStatsIndex
from mediamind.api import pages
from mediamind.api.routes import downloading as downloading_routes
from mediamind.api.routes import notices, ready_everywhere, suggestions
from mediamind.core.jobs import FolderBusy, FolderTaken, JobManager
from mediamind.core.libraries import LibraryRegistry, ScratchFolderError
from mediamind.core import foreground, marks, people_hub, placement, whos_who_cache
from mediamind.core.media_index import MediaIndex
from mediamind.core.quick_access import QuickAccessStore
from mediamind.core.recent import RecentFilesStore
from mediamind.core.settings import SettingsStore
from mediamind.core.thumb_prewarm import ThumbnailPrewarmer
from mediamind.providers.manager import ProviderManager
from mediamind.core.scanner import FolderNotResponding
from mediamind.store.db import LibraryOffline
from mediamind.store.db import IndexMoved
from mediamind.store.unified_views import IndexMissing

logger = logging.getLogger("mediamind.api")

_ARRIVALS_WAIT_FOR_BACKFILL_S = 300
FACE_LIBRARY_AFTER_S = 5.0  # the app has its first page by then

# Finished, one of these may have made a copy of a watched folder's file in another folder, or left
# one behind: the watched folder is compared again (core/copies.py). A duplicate check does it itself.
_CHANGES_FILES = {"faces", "people-move", "organize-execute", "global-move-execute", "misplaced-move",
                  "auto-file-undo", "faces-merge-execute", "faces-materialize-execute", ready_everywhere.JOB_TYPE}


# What these find is only shown once another job or a later read has taken it up, so their end
# drops no kept answer: one ends with every batch of files that arrives.
_CHANGES_NO_ANSWER = {"video-fingerprints", "ingest", "copies-recheck"}


@asynccontextmanager
async def _pages_lifespan(app: FastAPI):
    """The process that only answers what is on screen (api/pages.py): no jobs, no watching."""
    from mediamind.core import copies, example_cache

    copies.stand_aside = lambda: marks.at(marks.MOVING) > 0
    app.state.registry = LibraryRegistry()
    app.state.job_manager = JobManager()
    app.state.job_manager.set_event_loop(asyncio.get_event_loop())
    app.state.connection_manager = ConnectionManager()
    example_cache.only_shown()
    whos_who_cache.follow_marks()
    from mediamind.api.routes.people_view import people_layout

    people_hub.warm(app.state.registry, people_layout(app.state))
    loop_watch = asyncio.create_task(watch_loop())
    yield
    loop_watch.cancel()


@asynccontextmanager
async def _lifespan(app: FastAPI):
    # Initialise shared state before any request arrives.
    app.state.registry = LibraryRegistry()
    app.state.media_index = MediaIndex(browse_index_db_path())
    app.state.folder_stats = FolderStatsIndex(folder_stats_db_path())
    app.state.thumb_prewarmer = ThumbnailPrewarmer()
    app.state.quick_access = QuickAccessStore()
    app.state.recent_files = RecentFilesStore()
    app.state.settings = SettingsStore()
    # Injected in tests; created from config in production. Before `_backfill`, which asks it.
    if not hasattr(app.state, "providers") or app.state.providers is None:
        app.state.providers = ProviderManager(models_dir())
    app.state.job_manager = JobManager()
    app.state.job_manager.set_event_loop(asyncio.get_event_loop())
    loop_watch = asyncio.create_task(watch_loop())
    app.state.connection_manager = ConnectionManager()
    # Global indexes for watched-folder arrivals (docs/WATCHDOG_PLAN.md D3, D5): filled once per
    # start in the background (an offline vault is read from its off-drive index, never probed),
    # then kept fresh after every write request and finished job.
    from mediamind.core import copies, example_cache, thumbnail_filler, video_copies
    from mediamind.store import fingerprints

    def _backfill() -> None:
        with foreground.behind_pages():
            fingerprints.backfill(app.state.registry.list())
        example_cache.refresh(app.state.registry)
        with foreground.behind_pages():
            fingerprints.warm()
        # Pairs that came about while nothing compared them (a move, a scan of a full folder).
        compare_watched()
        app.state.video_filler.start()
        app.state.thumbnail_filler.start()

    def _load_what_stops_the_engine() -> None:
        if any(entry.kind == "insightface_pack" and app.state.providers.is_installed(entry.id)
               for entry in app.state.providers.entries()):
            from mediamind.providers.insightface_provider import load_what_stops_the_engine

            with foreground.behind_pages():
                load_what_stops_the_engine()

    # Not while the app starts: there it made the start 1.5 s longer on a busy computer.
    face_library = threading.Timer(FACE_LIBRARY_AFTER_S, _load_what_stops_the_engine)
    face_library.daemon = True
    face_library.start()

    def compare_watched() -> None:
        app.state.copies_recheck.ask([lib.id for lib in app.state.registry.list() if lib.watched])

    app.state.video_filler = video_copies.Filler(
        app.state.registry, app.state.job_manager, done=compare_watched, asked=lambda: _SlowRequestLog.open > 0,
        busy=lambda: any(j.type != "video-fingerprints" for j in app.state.job_manager.active_jobs()))
    # Thumbnails come before video fingerprints: they are what a page shows.
    app.state.thumbnail_filler = thumbnail_filler.Filler(
        busy=lambda: any(j.type != "video-fingerprints" for j in app.state.job_manager.active_jobs()))
    app.state.copies_recheck = copies.Recheck(
        app.state.registry, done=notices.forget_all,
        task=lambda folder: app.state.job_manager.task("", "copies-recheck", folder=folder))
    app.state.example_refresher = example_cache.Refresher(app.state.registry, on_startup=_backfill)

    from mediamind.core import departed
    from mediamind.core.jobs import FILE_JOB_TYPES

    marks.drop(marks.MOVING)  # left by an engine that was killed
    marks.drop(departed.NAME)  # nothing listed before this start is kept
    notices_watch = asyncio.create_task(_follow_notices())

    def _broadcast_job(job) -> None:
        if job.type in FILE_JOB_TYPES:
            moving = copies.stand_aside()
            if moving != (marks.at(marks.MOVING) > 0):
                marks.bump(marks.MOVING) if moving else marks.drop(marks.MOVING)
        if job.state in ("succeeded", "failed", "cancelled") and job.type not in _CHANGES_NO_ANSWER:
            app.state.example_refresher.mark(job.library_id)
            # A job writes long after its request answered (a move changes several folders), so
            # what was read while it ran is dropped here.
            placement.forget_named_files()
            suggestions.forget_all()
            notices.forget_all()
            if job.type != "people-export":  # an export only reads
                whos_who_cache.forget(by_watcher=job.triggered_by == "watcher")
                # What the watcher took in is picked up behind the People page (its snapshot sees
                # the index move); only what the user started makes the page wait for a fresh one.
                if job.triggered_by != "watcher":
                    people_hub.forget()
            if job.state != "failed" and job.type in _CHANGES_FILES:
                watched = [lib.id for lib in app.state.registry.list() if lib.watched]
                app.state.copies_recheck.ask([job.library_id] if job.library_id in watched else [job.library_id, *watched])
        app.state.connection_manager.broadcast_job(job)

    app.state.job_manager.set_broadcast(_broadcast_job)
    app.state.job_manager.folder_of = lambda library_id: lib.path if (lib := app.state.registry.get(library_id)) else ""
    # Fans every log record out to the in-app dev log console over the same
    # WS channel — a no-op in practice unless a client has it open (see
    # ConnectionManager.broadcast_log).
    log_handler = attach_websocket_handler(asyncio.get_event_loop(), app.state.connection_manager.broadcast_log)

    # Write-ahead journal auto-resume (ADR-0005): finish any file-move batch
    # that a previous run started but never completed (unmount/crash/power
    # loss). Runs off the startup thread so a large leftover batch can't block
    # the app coming up; missing source drives are simply skipped and picked up
    # whenever the drive is back and the app relaunches.
    from mediamind.core import journal as move_journal

    move_journal.configure(journals_dir())
    threading.Thread(target=move_journal.resume_pending, name="journal-resume", daemon=True).start()

    # Performance & Ingest V4: always-on incremental ingest. Idle (no walking,
    # no model loaded) unless the user has marked a folder as watched.
    # LibraryWatcher (native FS events, poll fallback) reports just the
    # changed paths; IngestWorker processes only those paths through the
    # shared per-file pipeline (core/ingest.py) instead of re-running a
    # whole-folder scan. See docs/PERFORMANCE_AND_INGEST_V4_PLAN.md.
    from mediamind.core.ingest_worker import IngestWorker
    from mediamind.core.watcher import LibraryWatcher

    pm = app.state.providers
    _default_entry = pm.default_entry(app.state.settings.active_provider_id)

    def _wait_for_backfill() -> None:
        # The first batches after a start (the catch-up) would otherwise see no other folder's
        # examples or fingerprints yet, and file nobody and miss every copy.
        if not app.state.example_refresher.ready.wait(timeout=_ARRIVALS_WAIT_FOR_BACKFILL_S):
            logger.warning("arrivals: startup backfill still running after %d s; going on", _ARRIVALS_WAIT_FOR_BACKFILL_S)

    def _check_copies_early(library_id: str, paths: list[str]):
        # Called before faces are looked for, so a copy shows without waiting for the model.
        from mediamind.core import arrivals

        _wait_for_backfill()
        checked = arrivals.check_copies(app.state.registry, library_id, paths)
        if checked.recorded or checked.duplicates:
            suggestions.forget_all()
            notices.forget_all()
        return checked

    def _sort_by_named_examples(library_id: str, paths: list[str], checked=None) -> None:
        # Watched folders (docs/WATCHDOG_PLAN.md D2): copy check, sort against every folder's
        # named examples, unknown faces, filing. One `arrivals` job, so the strip and
        # notifications show what happened; waited for, so the next batch never races it.
        from mediamind.core import arrivals

        lib = app.state.registry.get(library_id)
        if lib is None or not any(os.path.isfile(p) for p in paths):
            return  # removals only: nothing arrived

        def runner(ctx) -> dict:
            result = batch(ctx)
            found = result.pop("_summary", None)
            if found and found["files"]:
                app.state.arrival_summary.add(found["files"], found["copies"])
            return result

        def batch(ctx) -> dict:
            _wait_for_backfill()
            return arrivals.run_batch(app.state.registry, library_id, paths,
                                      _default_entry.id if _default_entry else None,
                                      lambda d, t, phase: ctx.report_progress(d, t, phase),
                                      never_file=app.state.watcher.take_caught_up(paths),
                                      faces=lambda p: app.state.registry.faces_watched(Path(p)), checked=checked)

        app.state.job_manager.run_sync(library_id, "arrivals", runner, triggered_by="watcher")

    def _follow_moves(library_id: str, paths: list[str]) -> list[str]:
        from mediamind.core import moved_outside

        rest = moved_outside.follow(app.state.registry, paths, lambda p: app.state.registry.faces_watched(Path(p)))
        if len(rest) < len(paths):
            suggestions.forget_all()
            notices.forget_all()
            whos_who_cache.forget(by_watcher=True)
        return rest

    app.state.ingest_worker = IngestWorker(
        app.state.registry,
        app.state.job_manager,
        provider_factory=(lambda: pm.create(_default_entry.id)) if _default_entry else None,
        provider_id=_default_entry.id if _default_entry else None,
        on_batch_done=_sort_by_named_examples,
        on_hashed=_check_copies_early,
        only_new=_follow_moves,
    )
    app.state.ingest_worker.start()

    def _on_watcher_change(lib, changed_paths: list[str]) -> None:
        from mediamind.core import own_moves

        arrived = own_moves.news(changed_paths)
        if len(arrived) < len(changed_paths):
            logger.info("watcher: %d of %d file(s) were put there by a move of ours; nothing to read",
                        len(changed_paths) - len(arrived), len(changed_paths))
        if arrived:
            app.state.ingest_worker.enqueue(lib.id, arrived)

    def _on_discovery(folder: str) -> None:
        # Tier-3 "system" mode only: a folder outside any registered library
        # got new media. Cheap — one small connection open/write/close on the
        # already-debounced flush, no hashing or model work. Opened per-call
        # (not held on app.state) since this fires from the watcher's own
        # background thread and sqlite3 connections aren't cross-thread safe.
        from mediamind.core import discovery

        conn = discovery.connect(discovery_db_path())
        try:
            discovery.record(conn, folder)
        finally:
            conn.close()

    from mediamind.core import downloading

    def _on_downloading(paths: list[str]) -> None:
        """What an earlier scan recorded of them goes. On a thread: the index may be busy."""
        def run() -> None:
            try:
                if downloading.forget(app.state.registry, paths):
                    suggestions.forget_all()
                    notices.forget_all()
                    whos_who_cache.forget(by_watcher=True)
            except Exception:
                logger.exception("files still downloading could not be taken out of the index")

        threading.Thread(target=run, name="still-downloading", daemon=True).start()

    app.state.watcher = LibraryWatcher(
        app.state.registry,
        _on_watcher_change,
        mode=lambda: app.state.settings.auto_scan_mode,
        on_discovery=_on_discovery,
        on_downloading=_on_downloading,
    )
    downloading.hand_over = app.state.watcher.wait_for
    app.state.watcher.start()
    from mediamind.store import missing_files

    # A file moved in Explorer is gone from one folder before it is seen in the other: its record
    # must still be there for the other to take over.
    def _arriving() -> list[str] | None:
        held = app.state.watcher.arriving()
        return None if held is None else held + app.state.ingest_worker.pending()

    missing_files.arriving = _arriving

    from mediamind.api.routes.scans import build_rescan_runner
    from mediamind.core import copies
    from mediamind.core.faces.rescan import Sweeper
    copies.stand_aside = lambda: any(j.type in FILE_JOB_TYPES for j in app.state.job_manager.active_jobs())

    def _scan_the_missed(lib, missed: list[str]) -> None:
        runner = build_rescan_runner(app.state, lib, missed)
        if runner is not None and app.state.job_manager.running_for(lib.id, "faces") is None:
            app.state.job_manager.start(lib.id, "faces", runner, triggered_by="watcher", where=Path(lib.path))

    app.state.faces_sweeper = Sweeper(
        app.state.registry, _scan_the_missed,
        busy=lambda: any(j.type != "video-fingerprints" for j in app.state.job_manager.active_jobs()))
    app.state.faces_sweeper.start()

    # One notification once the watched folders have been quiet for a while (the app shows it
    # when this job ends; core/arrival_summary.py).
    from mediamind.core import arrival_summary
    from mediamind.core import copies
    from mediamind.config import app_data_dir

    summary = app.state.arrival_summary = arrival_summary.ArrivalSummary(app_data_dir() / "arrival_summary.json")
    summary_stop = threading.Event()

    def _announce() -> None:
        def runner(_ctx) -> dict:
            return summary.take(lambda other, _lib_id: copies.Presence(app.state.registry.list()).state(other) != copies.GONE)

        app.state.job_manager.run_sync("", "arrivals-summary", runner, triggered_by="watcher")

    threading.Thread(
        target=arrival_summary.run, name="arrival-summary", daemon=True,
        args=(summary, summary_stop, lambda: app.state.ingest_worker.busy or app.state.watcher.changing(60),
              lambda: app.state.connection_manager.has_clients, _announce),
    ).start()

    yield
    loop_watch.cancel()
    notices_watch.cancel()
    face_library.cancel()
    summary_stop.set()
    # Daemon threads die with the process, nothing to join. The log handler
    # is the one thing that must be detached — it's registered on the root
    # logger, a global singleton outside this app instance's lifetime, so
    # leaving it attached after shutdown would accumulate one per app
    # instance created (e.g. once per test in the test suite).
    detach_websocket_handler(log_handler)
    app.state.watcher.stop()
    app.state.example_refresher.stop()
    app.state.video_filler.stop()
    app.state.thumbnail_filler.stop()
    app.state.faces_sweeper.stop()


# The People page's POSTs that only read: they must not throw its snapshot away.
# A tag is written into the snapshot in place (core/people_hub.retag).
_PEOPLE_READS = frozenset({"/v1/people-view/files", "/v1/people-view/export", "/v1/people-view/verify",
                           "/v1/people-view/person/move-plan", "/v1/people-view/person/move",
                           "/v1/people-view/person/recheck",  # a job writes later, and says so as it ends
                           "/v1/people-view/people-tags"})


# A delete names the folders its files were in (api/deleted_files.py), so Suggestions reads those
# again and not every folder there is.
_NAMES_ITS_FOLDERS = frozenset({"/v1/fs/delete", "/v1/fs/deleted"})


async def _follow_notices(every: float = 0.5) -> None:
    """What the user answered in the screen's process, for the Suggestions this one reads."""
    seen = {name: marks.at(name) for name in marks.names(marks.NOTICES)}
    while True:
        await asyncio.sleep(every)
        for name in marks.names(marks.NOTICES):
            if (now := marks.at(name)) != seen.get(name):
                seen[name] = now
                notices.forget(name.removeprefix(marks.NOTICES))


def _forget_notices(library_id: str | None, writes: bool) -> None:
    """Suggestions reads a folder again after a write to it. A write outside a folder (naming
    someone on People, a merge) can change what waits in every folder."""
    if library_id:
        notices.forget(library_id)
    elif writes:
        notices.forget_all()


class _ExampleCacheMarker:
    """After a successful write request, mark the library it touched for an example-cache
    refresh (core/example_cache.py). Plain ASGI, so reads (thumbnails) pay nothing."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS"):
            return await self.app(scope, receive, send)
        status = 500

        async def send_status(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                # Before the app hears that it is done: its next question may go to another process.
                if writes:
                    people_hub.forget()  # and a read made during the write does not outlive it
                if whos_who:
                    whos_who_cache.forget()
                if library_id:
                    placement.forget_named_files(library_id)
                _forget_notices(library_id, everywhere)
                if library_id and getattr(scope["app"].state, "pages_only", False):
                    marks.bump(marks.NOTICES + library_id)
            await send(message)

        parts = scope["path"].strip("/").split("/")
        library_id = parts[2] if parts[:2] == ["v1", "libraries"] and len(parts) > 2 else None
        if library_id:
            suggestions.forget(library_id)
            placement.forget_named_files(library_id)
        writes = scope["path"] not in _PEOPLE_READS
        everywhere = writes and scope["path"] not in _NAMES_ITS_FOLDERS
        _forget_notices(library_id, everywhere)
        # Who's who's kept answers go with any write but the check Who's who makes as it opens,
        # which changes the index only when a file is gone, and the index's number says so.
        whos_who = writes and not scope["path"].endswith("/files/forget-missing")
        if writes:
            people_hub.forget()  # names, merges, moves: the People page reads afresh
        # Who's who's answers stay until the write is done: each is kept for the moment of the
        # index it read (whos_who_cache.stamp), which a commit moves on, so one read during the
        # write is never kept past it, and the next question is answered from what is ready.
        await self.app(scope, receive, send_status)
        refresher = getattr(scope["app"].state, "example_refresher", None)
        if status < 400 and refresher is not None:
            refresher.mark_path(scope["path"])



SLOW_REQUEST_SECONDS = 0.25


class _SlowRequestLog:
    """Logs every request that took longer than SLOW_REQUEST_SECONDS, with its duration, so a slow
    screen can be traced to the call behind it. Plain ASGI: no extra task per request."""

    open = 0  # requests being answered now; only the event loop changes it

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        start = time.perf_counter()
        page = foreground.is_page(scope["path"])
        _SlowRequestLog.open += 1
        waited = [0.0]
        foreground.waited.set(waited)
        if page:
            foreground.opened()
        try:
            await self.app(scope, receive, send)
        finally:
            _SlowRequestLog.open -= 1
            if page:
                foreground.closed()
            took = time.perf_counter() - start
            if took >= SLOW_REQUEST_SECONDS:
                logger.info("slow request: %s %s took %.2f s (%.2f s waiting for a turn)",
                            scope["method"], scope["path"], took, waited[0])


def create_app(
    token: str | None = None,
    provider_manager: ProviderManager | None = None,
    pages_only: bool = False,
) -> FastAPI:
    """Build the API app.

    `token` guards every HTTP route (see security.py). WebSocket auth is handled
    inline in the /v1/progress endpoint (middleware cannot intercept WS scopes).
    `provider_manager` is injected in tests so no real model download is needed.
    `pages_only`: the second process, which answers the questions in api/pages.py and nothing else.
    """
    _token = token or os.environ.get("MEDIAMIND_TOKEN")

    app = FastAPI(
        title="MediaMind Engine",
        version=__version__,
        docs_url="/docs",
        lifespan=_pages_lifespan if pages_only else _lifespan,
    )
    app.state.pages_only = pages_only
    if pages_only:
        app.add_middleware(pages.OnlyPages)
    app.add_middleware(TokenAuthMiddleware, token=_token)
    app.add_middleware(_ExampleCacheMarker)
    app.add_middleware(_SlowRequestLog)

    # Per-request logging is a BaseHTTPMiddleware sub-task on every request and
    # spams one line per thumbnail tile; opt in with MEDIAMIND_LOG_REQUESTS when
    # debugging the API, off by default so browsing stays cheap.
    if os.environ.get("MEDIAMIND_LOG_REQUESTS"):
        @app.middleware("http")
        async def log_requests(request: Request, call_next):
            start = time.perf_counter()
            response = await call_next(request)
            duration_ms = (time.perf_counter() - start) * 1000
            logger.info(
                "%s %s -> %d (%.1fms)",
                request.method,
                request.url.path,
                response.status_code,
                duration_ms,
            )
            return response

    @app.exception_handler(ScratchFolderError)
    async def scratch_folder_handler(request: Request, exc: ScratchFolderError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.exception_handler(LibraryOffline)
    async def library_offline_handler(request: Request, exc: LibraryOffline) -> JSONResponse:
        # ADR-0004: the drive is unmounted and this library has no off-drive
        # index yet. Not an error — the UI badges it "offline" and offers to
        # connect the drive. 409 (conflict with current state), not 500.
        return JSONResponse(status_code=409, content={"detail": "library_offline", "root": exc.root})

    @app.exception_handler(FolderTaken)
    async def folder_taken_handler(request: Request, exc: FolderTaken) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(FolderBusy)
    async def folder_busy_handler(request: Request, exc: FolderBusy) -> JSONResponse:
        # The header tells the app to send the same request again (MediaMindApiClient.SendRequestAsync).
        logger.info("%s %s waits for background work (%s)", request.method, request.url.path, exc.job.type)
        return JSONResponse(status_code=409, content={"detail": str(exc)}, headers={"X-MediaMind-Busy": "background"})

    @app.exception_handler(IndexMissing)
    @app.exception_handler(IndexMoved)
    async def index_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.error("%s", exc)
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(FolderNotResponding)
    async def folder_not_responding_handler(request: Request, exc: FolderNotResponding) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    # A network drive or vault that drops mid-request: out of reach for now, not a bug. Windows
    # error codes: 53/67 path or name not found, 59 network error, 64 name deleted, 121 timeout,
    # 1117 I/O device error, 1231 network unreachable, 1326 a locked vault ("user name or password
    # is incorrect").
    _DRIVE_GONE = {53, 59, 64, 67, 121, 1117, 1231, 1326}

    @app.exception_handler(OSError)
    async def drive_error_handler(request: Request, exc: OSError) -> JSONResponse:
        if getattr(exc, "winerror", None) not in _DRIVE_GONE:
            return await unhandled_exception_handler(request, exc)
        logger.warning("Drive out of reach on %s %s (WinError %s)", request.method, request.url.path, exc.winerror)
        return JSONResponse(status_code=409, content={"detail": "The drive is out of reach. Check that it is connected."})

    # Another job held the index's write lock past the busy timeout (a long sort or a move's
    # index update): busy for now, not a bug. The app shows the reason instead of "internal server error".
    @app.exception_handler(sqlite3.OperationalError)
    async def index_busy_handler(request: Request, exc: sqlite3.OperationalError) -> JSONResponse:
        if "locked" not in str(exc) and "busy" not in str(exc):
            return await unhandled_exception_handler(request, exc)
        logger.warning("Index busy on %s %s: %s", request.method, request.url.path, exc)
        # An answer that only writes the index did nothing yet: the app sends it again by itself until
        # it is saved (SendRequestAsync), so the user goes on answering meanwhile.
        from mediamind.api import pages

        again = request.method != "GET" and pages.answered_here(request.method, request.url.path)
        return JSONResponse(status_code=409, content={
            "detail": "MediaMind is busy saving another change. Try again in a moment."},
            headers={"X-MediaMind-Busy": "index"} if again else None)

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled exception on %s %s", request.method, request.url.path)
        return JSONResponse(status_code=500, content={"detail": "internal server error"})

    # Store the raw token so the WS endpoint can validate it without going through
    # middleware (BaseHTTPMiddleware only sees HTTP scopes, not WebSocket upgrades).
    app.state.token = _token

    # Stash the injected provider_manager (lifespan picks it up if set).
    app.state.providers = provider_manager

    @app.get("/v1/health")
    def health() -> dict:
        return {"status": "ok", "version": __version__}

    @app.websocket("/v1/progress")
    async def progress_ws(ws: WebSocket, token: str | None = Query(default=None)):
        # The app sends the token as a header, so it never lands in an access log line; the
        # query parameter stays for older clients.
        await app.state.connection_manager.handle(
            ws,
            token=ws.headers.get(TOKEN_HEADER) or token,
            job_manager=app.state.job_manager,
            app_token=app.state.token,
        )

    from mediamind.api.routes import libraries
    from mediamind.api.routes import files
    from mediamind.api.routes import fs
    from mediamind.api.routes import fs_ops
    from mediamind.api.routes import scans
    from mediamind.api.routes import duplicates
    from mediamind.api.routes import providers
    from mediamind.api.routes import persons
    from mediamind.api.routes import organize
    from mediamind.api.routes import pending
    from mediamind.api.routes import multi_person
    from mediamind.api.routes import bindings
    from mediamind.api.routes import faces_prep
    from mediamind.api.routes import materialize
    from mediamind.api.routes import duplicate_flags
    from mediamind.api.routes import global_people
    from mediamind.api.routes import people_view
    from mediamind.api.routes import people_hub as people_hub_routes
    from mediamind.api.routes import person_page
    from mediamind.api.routes import unprocessed
    from mediamind.api.routes import teach
    from mediamind.api.routes import teach_pick
    from mediamind.api.routes import people_folders
    from mediamind.api.routes import folder_choices, ignored_files
    from mediamind.api.routes import inbox
    from mediamind.api.routes import suggestions
    from mediamind.api.routes import studio
    from mediamind.api.routes import folder_inbox, index, misplaced

    app.include_router(libraries.router, prefix="/v1")
    app.include_router(files.router, prefix="/v1")
    app.include_router(fs.router, prefix="/v1")
    app.include_router(fs_ops.router, prefix="/v1")
    app.include_router(scans.router, prefix="/v1")
    app.include_router(duplicates.router, prefix="/v1")
    app.include_router(providers.router, prefix="/v1")
    app.include_router(persons.router, prefix="/v1")
    app.include_router(organize.router, prefix="/v1")
    app.include_router(pending.router, prefix="/v1")
    app.include_router(multi_person.router, prefix="/v1")
    app.include_router(bindings.router, prefix="/v1")
    app.include_router(faces_prep.router, prefix="/v1")
    app.include_router(materialize.router, prefix="/v1")
    app.include_router(duplicate_flags.router, prefix="/v1")
    # Before global_people: its GET /people/{id} would take /people/ready-everywhere.
    app.include_router(ready_everywhere.router, prefix="/v1")
    app.include_router(global_people.router, prefix="/v1")
    app.include_router(people_view.router, prefix="/v1")
    app.include_router(people_hub_routes.router, prefix="/v1")
    app.include_router(person_page.router, prefix="/v1")
    app.include_router(unprocessed.router, prefix="/v1")
    app.include_router(teach.router, prefix="/v1")
    app.include_router(teach_pick.router, prefix="/v1")
    app.include_router(people_folders.router, prefix="/v1")
    app.include_router(ignored_files.router, prefix="/v1")
    app.include_router(folder_choices.router, prefix="/v1")
    app.include_router(inbox.router, prefix="/v1")
    app.include_router(downloading_routes.router, prefix="/v1")
    app.include_router(misplaced.router, prefix="/v1")
    app.include_router(suggestions.router, prefix="/v1")
    app.include_router(notices.router, prefix="/v1")
    app.include_router(studio.router, prefix="/v1")
    app.include_router(folder_inbox.router, prefix="/v1")
    app.include_router(index.router, prefix="/v1")

    return app
