"""In-process background job manager.

One daemon thread per job; cooperative cancellation via threading.Event.
Jobs are ephemeral (in-memory); results are written to SQLite by the runner.
Concurrency policy: at most one active job of a given *type* per library
(two dedupe scans can't overlap, but a dedupe scan and a face scan can —
they touch disjoint tables and only read the filesystem). Destructive
operations (organize, trash) still refuse to start while ANY job is active
for the library via `running_for(library_id)` with no type filter.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable, Iterator

logger = logging.getLogger("mediamind.jobs")

# Every job writes a progress line this often, so a log alone shows whether a
# long job is moving and how fast.
_PROGRESS_LOG_SECONDS = 10.0

# Job types that must never overlap ANY other job for the same library, in
# either direction: a destructive move/delete batch racing a scan's
# files.path rewrites, or two destructive batches racing each other, can
# corrupt the index or duplicate a move (audit findings F8/F21). Two scans of
# *different* type (dedupe/faces) may still run concurrently — both are
# read-only filesystem walks touching disjoint tables, which is why this is a
# separate, stricter set rather than folded into the same-type check below.
EXCLUSIVE_JOB_TYPES = {
    "dedupe-execute",
    "people-move",
    "organize-execute",
    "faces-merge-execute",
    "faces-materialize-execute",
}


@dataclass
class Job:
    id: str
    library_id: str
    type: str   # "dedupe" | "faces" | "provider-download" | "dedupe-execute"
    state: str  # queued | running | succeeded | failed | cancelled
    phase: str = ""
    done: int = 0
    total: int = 0
    detail: str = ""  # what is being worked on right now (a file name), for the live progress display
    stats: dict = field(default_factory=dict)  # running counters for the live progress display
    error: str = ""
    result: dict | None = None
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    triggered_by: str = "user"  # "user" | "watcher" (Phase 8 auto-scan) — UI copy only


class JobContext:
    """Passed to a runner function; bridges threaded progress into the asyncio loop."""

    # Throttle: emit at most one progress event per _INTERVAL seconds from threads.
    _INTERVAL = 0.2

    def __init__(
        self,
        job: Job,
        cancel_event: threading.Event,
        loop: asyncio.AbstractEventLoop | None,
        on_progress: Callable[[Job], None] | None,
    ) -> None:
        """`loop`/`on_progress` may be None when there is no app to notify (the CLI)."""
        self._job = job
        self._cancel = cancel_event
        self._loop = loop
        self._on_progress = on_progress
        self._last_emit = 0.0
        self._last_log = 0.0

    @property
    def job_id(self) -> str:
        return self._job.id

    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def report_progress(
        self, done: int, total: int, phase: str = "", detail: str | None = None, stats: dict | None = None
    ) -> None:
        self._job.done = done
        self._job.total = total
        if phase and phase != self._job.phase:
            logger.info("Job %s (%s): phase %s", self._job.id, self._job.type, phase)
        if phase:
            self._job.phase = phase
        if detail is not None:
            self._job.detail = detail
        if stats is not None:
            self._job.stats = dict(stats)
        now = time.monotonic()
        if now - self._last_log >= _PROGRESS_LOG_SECONDS:
            self._last_log = now
            logger.info("Job %s (%s) %s: %d/%d", self._job.id, self._job.type, self._job.phase, done, total)
        if self._loop is not None and now - self._last_emit >= self._INTERVAL:
            self._last_emit = now
            try:
                self._loop.call_soon_threadsafe(self._on_progress, self._job)
            except RuntimeError:
                pass  # loop closed (e.g. test teardown)


class JobManager:
    """Thread-safe registry of running and recently-finished jobs."""

    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self._done_events: dict[str, threading.Event] = {}
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        # Set by api/ws.py once the broadcast channel is ready.
        self._broadcast: Callable[[Job], None] | None = None

    def set_event_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def set_broadcast(self, fn: Callable[[Job], None]) -> None:
        self._broadcast = fn

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def running_for(self, library_id: str, job_type: str | None = None) -> Job | None:
        """Return an active (queued or running) job for this library, if any.

        job_type=None matches any type — used by guards that must block on all
        activity (organize/trash execute). Pass a type to only match same-type
        jobs, which lets independent scan types run concurrently. "queued" is
        included so a double-submit can't slip in before the worker thread
        flips the state to "running".
        """
        with self._lock:
            for job in self._jobs.values():
                if job.library_id != library_id:
                    continue
                if job.state not in ("queued", "running"):
                    continue
                if job_type is not None and job.type != job_type:
                    continue
                return job
        return None

    def blocking_for(self, library_id: str, timeout: float = 60.0) -> Job | None:
        """`running_for(library_id)` for a user's action: the watcher's background work (an
        ingest of new arrivals, often set off by the user's own last move) is waited out
        instead of refusing the action. Only a job the user started, or background work
        still running after `timeout`, is returned as blocking."""
        deadline = time.monotonic() + timeout
        while True:
            job = self.running_for(library_id)
            if job is None or not (job.type == "ingest" or job.triggered_by == "watcher"):
                return job
            if time.monotonic() >= deadline:
                return job
            time.sleep(0.2)

    def active_jobs(self) -> list[Job]:
        """Non-terminal jobs — sent as a snapshot to newly connected WS clients."""
        with self._lock:
            return [j for j in self._jobs.values() if j.state in ("queued", "running")]

    # ------------------------------------------------------------------
    # Mutations
    # ------------------------------------------------------------------

    def start(
        self,
        library_id: str,
        job_type: str,
        runner: Callable[["JobContext"], dict],
        triggered_by: str = "user",
    ) -> Job:
        job_id = uuid.uuid4().hex[:12]
        job = Job(id=job_id, library_id=library_id, type=job_type, state="queued", triggered_by=triggered_by)
        cancel_event = threading.Event()
        done_event = threading.Event()

        with self._lock:
            self._jobs[job_id] = job
            self._cancel_events[job_id] = cancel_event
            self._done_events[job_id] = done_event

        loop = self._loop or asyncio.get_event_loop()
        ctx = JobContext(job, cancel_event, loop, self._emit)
        thread = threading.Thread(
            target=self._worker, args=(job, ctx, runner, cancel_event, done_event), daemon=True
        )
        thread.start()
        return job

    def run_sync(
        self,
        library_id: str,
        job_type: str,
        runner: Callable[["JobContext"], dict],
        triggered_by: str = "user",
    ) -> Job:
        """Like `start()`, but blocks until the job reaches a terminal state
        before returning.

        Used by routes that keep a synchronous HTTP contract (the caller
        awaits the response directly, no polling) but still need the
        operation visible to `running_for()`/`EXCLUSIVE_JOB_TYPES` for its
        whole duration, so a concurrent scan or another exclusive job can't
        race it (F8/F21) — this only changes when the *route* returns, not
        how the job itself runs. Progress is still broadcast over the WS as
        usual; nothing currently listens for these job types, which is
        harmless.
        """
        job = self.start(library_id, job_type, runner, triggered_by)
        self._done_events[job.id].wait()
        return job

    @contextlib.contextmanager
    def mark_busy(self, library_id: str, job_type: str) -> Iterator[None]:
        """Register a bare presence in the job registry for the duration of
        the `with` block — no thread, no progress, no cancellation, just
        bookkeeping so `running_for()`/`EXCLUSIVE_JOB_TYPES` see this
        library as busy. For routes (merge-into-folder, materialize) whose
        batches are small enough that a caller-facing progress UI isn't
        worth building, but which still must not race a concurrent scan or
        another exclusive job (F8/F21) — `run_sync`/`start` are for routes
        that *do* want progress reporting via JobContext.
        """
        job_id = uuid.uuid4().hex[:12]
        job = Job(id=job_id, library_id=library_id, type=job_type, state="running")
        with self._lock:
            self._jobs[job_id] = job
        try:
            yield
        finally:
            job.state = "succeeded"
            job.finished_at = time.time()

    def cancel(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            event = self._cancel_events.get(job_id)
        if job is None or job.state not in ("queued", "running"):
            return False
        if event:
            event.set()
        return True

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _emit(self, job: Job) -> None:
        """Called in the asyncio event loop (via call_soon_threadsafe)."""
        if self._broadcast:
            self._broadcast(job)

    def _worker(
        self,
        job: Job,
        ctx: JobContext,
        runner: Callable[[JobContext], dict],
        cancel_event: threading.Event,
        done_event: threading.Event,
    ) -> None:
        loop = self._loop or asyncio.get_event_loop()
        job.state = "running"
        started = time.monotonic()
        logger.info("Job %s started (type=%s, library=%s, by=%s)", job.id, job.type, job.library_id, job.triggered_by)
        try:
            loop.call_soon_threadsafe(self._emit, job)
        except RuntimeError:
            pass
        try:
            result = runner(ctx)
            if cancel_event.is_set():
                # What a cancel did (e.g. "put back 12 files") is kept when the runner says.
                job.result = result or None
                job.finished_at = time.time()
                job.state = "cancelled"
            else:
                job.result = result
                job.finished_at = time.time()
                job.state = "succeeded"
        except Exception as exc:
            job.error = str(exc)
            logger.exception("Job %s (type=%s, library=%s) failed", job.id, job.type, job.library_id)
            job.finished_at = time.time()
            job.state = "failed"
        finally:
            logger.info("Job %s %s in %.1fs: %.500s", job.id, job.state, time.monotonic() - started,
                        job.error or job.result)
            # `state` is written last on every path above so that any thread
            # observing a terminal state (e.g. an API request polling job
            # status) never sees it before result/error/finished_at are set.
            try:
                loop.call_soon_threadsafe(self._emit, job)
            except RuntimeError:
                pass  # loop closed (e.g. test teardown)
            done_event.set()
