"""In-process background job manager.

One daemon thread per job; cooperative cancellation via threading.Event.
Jobs are ephemeral (in-memory); results are written to SQLite by the runner.
Concurrency policy: at most one active job of a given *type* per library
(two dedupe scans can't overlap, but a dedupe scan and a face scan can —
they touch disjoint tables and only read the filesystem). Destructive
operations never overlap another job in the same folder.

Nothing the user asks for is refused because something else is running. A job that needs its folder
to itself (FOLDER_JOB_TYPES) is taken at once and queues behind whatever works there, in the order
asked (`takes`); it works out what to do when its turn comes. An action done within its request waits
in `wait_until_free`, and the app sends the request again until the folder is free.

Long scans (HEAVY_JOB_TYPES started with `where=`) queue: one per drive, one
face scan in the whole app, user before watcher, then first come first served.
Everything else starts at once. Why, and the full list: docs/WORK_SCHEDULING.md.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sys
import threading
import time
import traceback
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Iterator

from mediamind.core.drives import drive_key

logger = logging.getLogger("mediamind.jobs")

# Every job writes a progress line this often, so a log alone shows whether a
# long job is moving and how fast.
_PROGRESS_LOG_SECONDS = 10.0
# A running job that reports nothing for this long is logged with the line it is on.
_STALL_SECONDS = 60.0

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

# Jobs that move or remove the user's files. Nothing else reads the drives to check what is there
# while one runs (core/copies.stand_aside).
FILE_JOB_TYPES = EXCLUSIVE_JOB_TYPES | {"inbox-remove-copies", "misplaced-move", "auto-file", "auto-file-undo", "global-move-execute"}

# Jobs that take only the files of their next step (core/file_claims.py), so other work in the
# same folder never waits for them.
PER_FILE_JOB_TYPES = {"inbox-remove-copies"}

# Jobs that need their folder to themselves. `start` queues them behind whatever works there. Looking
# and taking are one step, there and in `mark_busy`: a route that looks first would let two in.
# "folder-choices" moves no file: it puts the index right after a choice made while other work ran.
FOLDER_JOB_TYPES = FILE_JOB_TYPES - PER_FILE_JOB_TYPES - {"auto-file"} | {"folder-choices"}

# Long scans that read a whole folder and, for faces, run the model. They queue
# (see _blocker); round-robin between two scans of one drive would interleave
# their reads and slow both, so each runs to the end before the next starts.
HEAVY_JOB_TYPES = {"dedupe", "faces", "video-fingerprints"}
# phase of a heavy job still in the queue ("queued" alone also covers the
# moment between start() and its thread picking it up).
WAITING = "waiting"


@dataclass
class Job:
    id: str
    library_id: str
    type: str   # "dedupe" | "faces" | "provider-download" | "dedupe-execute"
    state: str  # queued | running | succeeded | failed | cancelled
    phase: str = ""
    done: int = 0
    total: int = 0
    folder: str = ""  # the folder it works in, shown as a path on every task; follows a job from folder to folder
    person: str = ""  # who it is for, when it is about one person
    detail: str = ""  # what is being worked on right now (a file name), for the live progress display
    stats: dict = field(default_factory=dict)  # running counters for the live progress display
    error: str = ""
    result: dict | None = None
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    triggered_by: str = "user"  # "user" | "watcher" (Phase 8 auto-scan); watcher jobs queue behind user ones
    shown: bool = True  # False: only keeps others off its folder; never sent to the screen
    takes: tuple[str, ...] = ()  # every folder (library id) a FOLDER_JOB_TYPES job needs to itself
    device: str = ""  # drive a heavy job reads (core/drives.drive_key); "" = not queued
    progress_at: float = field(default_factory=time.monotonic)  # last report, for the stall warning
    # A long scan says up front what it will do: the step names, which one is running (0-based)
    # and how far the whole job is (0-100, never backwards). Empty for jobs without a plan.
    steps: list[str] = field(default_factory=list)
    step: int = 0
    percent: float = 0.0
    plan: dict[str, tuple[int, float, float]] = field(default_factory=dict)  # phase -> (step, from, share)


def _read_bytes() -> int:
    """Bytes this process has read so far, the index included; 0 where the system does not say."""
    try:
        if sys.platform != "win32":
            with open("/proc/self/io") as fh:
                return int(next(line for line in fh if line.startswith("rchar")).split()[1])
        import ctypes

        counters = (ctypes.c_ulonglong * 6)()  # IO_COUNTERS; the fourth is ReadTransferCount
        this_process = ctypes.c_void_p(-1)
        return counters[3] if ctypes.windll.kernel32.GetProcessIoCounters(this_process, counters) else 0
    except Exception:
        return 0


class _StepClock:
    """How long each step of a job took, what the engine read and how busy it was meanwhile: a slow
    step with a low CPU share waited for a drive. Both are the whole engine's, not only this job's."""

    def __init__(self) -> None:
        self._steps: dict[str, list[float]] = {}  # name -> seconds, CPU seconds, bytes read
        self._name = ""
        self._at = self._now()

    @staticmethod
    def _now() -> tuple[float, float, int]:
        return time.monotonic(), time.process_time(), _read_bytes()

    def step(self, name: str) -> None:
        if name == self._name:
            return
        now = self._now()
        if self._name:
            sums = self._steps.setdefault(self._name, [0.0, 0.0, 0.0])
            for i in range(3):
                sums[i] += now[i] - self._at[i]
        self._name, self._at = name, now

    def text(self) -> str:
        self.step("")
        return ", ".join(f"{name} {s:.1f} s ({cpu / s:.0%} of one core, {read / 1e6:.0f} MB read)"
                         for name, (s, cpu, read) in self._steps.items() if s >= 0.05)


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
        self._clock = _StepClock()

    @property
    def job_id(self) -> str:
        return self._job.id

    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def step(self, name: str) -> None:
        """What the time from now on is counted under in `log_steps`. A new phase starts one by itself."""
        self._clock.step(name)

    def log_steps(self) -> None:
        """One line saying where the job's time went. JobManager calls it; a runner run outside it does so itself."""
        if text := self._clock.text():
            logger.info("Job %s (%s) steps: %s", self._job.id, self._job.type, text)

    def set_plan(self, steps: list[tuple[str, dict[str, float]]]) -> None:
        """Name every step before the work starts: [(step, {phase: share of the whole job})].
        The first plan wins, so a job made of two runners keeps the one that covers both."""
        if self._job.plan:
            return
        whole = sum(share for _, phases in steps for share in phases.values())
        before = 0.0
        for i, (name, phases) in enumerate(steps):
            self._job.steps.append(name)
            for phase, share in phases.items():
                self._job.plan[phase] = (i, before, share * 100 / whole)
                before += share * 100 / whole

    def _advance(self, done: int, total: int, phase: str) -> None:
        if (at := self._job.plan.get(phase or self._job.phase)) is None:
            return  # a side report inside a step
        step, before, share = at
        self._job.step = max(self._job.step, step)
        self._job.percent = max(self._job.percent, before + (share * min(done / total, 1) if total else 0))

    def report_progress(
        self, done: int, total: int, phase: str = "", detail: str | None = None, stats: dict | None = None,
        folder: str | None = None,
    ) -> None:
        self._advance(done, total, phase)
        self._job.progress_at = time.monotonic()
        self._job.done = done
        self._job.total = total
        if phase and phase != self._job.phase:
            logger.info("Job %s (%s): phase %s", self._job.id, self._job.type, phase)
            self.step(phase)
        if phase:
            self._job.phase = phase
        if detail is not None:
            self._job.detail = detail
        if folder is not None:
            self._job.folder = folder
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


def _in_background(job: Job) -> bool:
    return job.type == "ingest" or job.triggered_by == "watcher"


class FolderBusy(RuntimeError):
    """Other work in the folder kept a user's action from starting. Nothing was done, so the same
    request may simply be sent again: the app does that by itself."""

    def __init__(self, job: Job) -> None:
        self.job = job
        super().__init__("MediaMind is still working in this folder. This starts when that is done.")


class FolderTaken(FolderBusy):
    """Another job took this folder between the look and the take. Nothing was done."""


class JobManager:
    """Thread-safe registry of running and recently-finished jobs."""

    _USER_FIRST_SECONDS = 10.0  # how long background work stands aside after a user's action last asked
    _USER_JOB_SECONDS = 3.0  # how long one request waits for a job the user started before the app asks again

    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self._done_events: dict[str, threading.Event] = {}
        self._lock = threading.Lock()
        self._changed = threading.Condition(self._lock)  # a job ended or was cancelled: queued jobs look again
        self._loop: asyncio.AbstractEventLoop | None = None
        # Set by api/ws.py once the broadcast channel is ready.
        self._broadcast: Callable[[Job], None] | None = None
        self._user_waits: dict[str, float] = {}  # library -> until when background work stands aside
        self.folder_of: Callable[[str], str] = lambda library_id: ""  # set by the app: a registered folder's path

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
        flips the state to "running". A scan still waiting in the queue does
        not block other work on its library (job_type=None): it checks again
        for exclusive jobs before it starts. Neither does a PER_FILE_JOB_TYPES job.
        """
        with self._lock:
            return self._running_for(library_id, job_type)

    def _running_for(self, library_id: str, job_type: str | None = None) -> Job | None:
        """`running_for` for a caller that holds _lock."""
        for job in self._jobs.values():
            if job.library_id != library_id and library_id not in job.takes:
                continue
            if job.state not in ("queued", "running"):
                continue
            if job_type is not None and job.type != job_type:
                continue
            if job_type is None and (job.phase == WAITING or job.type in PER_FILE_JOB_TYPES):
                continue
            return job
        return None

    def _add(self, job: Job) -> None:
        """Put `job` in the registry, or raise FolderTaken: looking and taking are one step. Caller
        holds _lock. Background work is not looked at here: `wait_until_free` waits it out before."""
        if job.library_id and job.type in FOLDER_JOB_TYPES:
            other = self._running_for(job.library_id)
            if other is not None and not _in_background(other):
                raise FolderTaken(other)
        self._jobs[job.id] = job

    def wait_until_free(self, library_id: str, timeout: float = 60.0) -> None:
        """For a user's action done within its request: returns once nothing else works in this
        folder. Background work (an ingest of new arrivals, often set off by the user's own last
        move) is waited out and starts nothing new there meanwhile (user_waits). Otherwise, or after
        a moment when the user's own job is in the way, FolderBusy: the app asks again, so no
        request sits on a thread for the length of a scan. Call it before anything is changed."""
        started = time.monotonic()
        while (job := self.running_for(library_id)) is not None:
            now = time.monotonic()
            background = _in_background(job)
            if background:
                self._user_waits[library_id] = now + self._USER_FIRST_SECONDS
            if now - started >= (timeout if background else min(timeout, self._USER_JOB_SECONDS)):
                raise FolderBusy(job)
            time.sleep(0.2)

    def user_waits(self, library_id: str) -> bool:
        """A user's action is waiting for this folder: background work starts nothing new in it."""
        return self._user_waits.get(library_id, 0.0) > time.monotonic()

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
        where: Path | None = None,
        folder: str | Path = "",
        person: str = "",
        takes: Iterable[str] = (),
    ) -> Job:
        """`where`: the folder a HEAVY_JOB_TYPES job reads. Given, the job waits its turn on that drive.
        `folder` and `person` say on screen where it works and for whom: `where` or the library's
        own folder when not given. `takes`: the folders a FOLDER_JOB_TYPES job needs to itself, its
        own library's when not given; it waits for them, so `runner` looks at the files itself."""
        job_id = uuid.uuid4().hex[:12]
        job = Job(id=job_id, library_id=library_id, type=job_type, state="queued", triggered_by=triggered_by,
                  folder=str(folder or where or self.folder_of(library_id)), person=person,
                  device=drive_key(where) if where is not None and job_type in HEAVY_JOB_TYPES else "")
        if job_type in FOLDER_JOB_TYPES:
            job.takes = tuple(sorted({t for t in (library_id, *takes) if t}))
        cancel_event = threading.Event()
        done_event = threading.Event()

        with self._lock:
            if job.device or self._blocker(job) is not None:
                job.phase = WAITING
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
        where: Path | None = None,
        folder: str | Path = "",
        person: str = "",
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
        job = self.start(library_id, job_type, runner, triggered_by, where, folder, person)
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
        job = Job(id=job_id, library_id=library_id, type=job_type, state="running", shown=False)
        with self._lock:
            self._add(job)
        try:
            yield
        finally:
            with self._changed:
                job.state = "succeeded"
                job.finished_at = time.time()
                self._changed.notify_all()

    @contextlib.contextmanager
    def task(self, library_id: str, job_type: str, folder: str | Path = "", show_after: float = 1.5) -> Iterator["JobContext"]:
        """Background work done on the caller's own thread, as a job with progress and an end. It is
        shown once it has run for `show_after` seconds: a single small picture is over before a
        line about it could be read."""
        job = Job(id=uuid.uuid4().hex[:12], library_id=library_id, type=job_type, state="running", triggered_by="watcher",
                  folder=str(folder or self.folder_of(library_id)), shown=False)
        started = time.monotonic()

        def emit() -> None:
            if self._loop is not None:
                try:
                    self._loop.call_soon_threadsafe(self._emit, job)
                except RuntimeError:
                    pass  # loop closed (e.g. test teardown)

        def show() -> None:
            job.shown = True
            emit()

        ctx = JobContext(job, threading.Event(), self._loop, lambda j: self._emit(j) if j.shown else None)
        timer = threading.Timer(show_after, show)
        timer.daemon = True
        with self._lock:
            self._jobs[job.id] = job
        timer.start()
        logger.info("Job %s started (type=%s, library=%s, by=watcher)", job.id, job.type, library_id)
        state = "failed"
        try:
            yield ctx
            state = "succeeded"
        except Exception as exc:
            job.error = str(exc)
            raise
        finally:
            timer.cancel()
            with self._changed:
                job.finished_at = time.time()
                job.state = state
                self._changed.notify_all()
            logger.info("Job %s (%s) %s in %.1fs", job.id, job.type, state, time.monotonic() - started)
            ctx.log_steps()
            if job.shown:
                emit()

    def cancel(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            event = self._cancel_events.get(job_id)
        if job is None or job.state not in ("queued", "running"):
            return False
        if event:
            event.set()
        with self._changed:
            self._changed.notify_all()
        return True

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _emit(self, job: Job) -> None:
        """Called in the asyncio event loop (via call_soon_threadsafe)."""
        if self._broadcast:
            self._broadcast(job)

    def _blocker(self, job: Job) -> Job | None:
        """The job `job` must wait for, or None when it may start. Caller holds _lock.

        A heavy job waits while: another heavy job reads the same drive; another face
        scan runs anywhere (one model, one graphics chip: two at once each run at half
        speed and hold two models in memory); an exclusive job (a move, a delete) works
        on its library; or a job ahead of it in the queue wants the same slot.

        A job that takes folders waits for whatever works in one of them, and for the ones that asked
        for one before it; not for a scan that has not started, which looks again before it does."""
        if job.type in FOLDER_JOB_TYPES:
            before = True  # by the order they were taken in: two can have the same time
            for other in self._jobs.values():
                if other is job:
                    before = False
                    continue
                if other.state not in ("queued", "running") or other.type in PER_FILE_JOB_TYPES:
                    continue
                if not set(job.takes) & {other.library_id, *other.takes}:
                    continue
                if other.phase == WAITING and (other.type not in FOLDER_JOB_TYPES or not before):
                    continue
                return other
            return None

        def conflicts(a: Job, b: Job) -> bool:
            return a.device == b.device or (a.type == "faces" and b.type == "faces")

        def rank(j: Job) -> tuple:
            return (j.triggered_by != "user", j.created_at)

        for other in self._jobs.values():
            if other is job or other.state not in ("queued", "running"):
                continue
            if job.library_id in (other.library_id, *other.takes) and other.type in EXCLUSIVE_JOB_TYPES | {"folder-choices"}:
                return other
            if other.type not in HEAVY_JOB_TYPES or not other.device:
                continue
            ahead = other.phase != WAITING or rank(other) < rank(job)
            if ahead and conflicts(other, job):
                return other
        return None

    def _wait_turn(self, job: Job, cancel_event: threading.Event) -> bool:
        """Block until `job` may start. False when it was cancelled while waiting."""
        waited = time.monotonic()
        logged_for = None
        with self._changed:
            while True:
                if cancel_event.is_set():
                    return False
                blocker = self._blocker(job)
                if blocker is None:
                    job.phase = ""
                    job.state = "running"
                    break
                if _in_background(blocker):  # it starts nothing new here while this waits
                    for library_id in job.takes:
                        self._user_waits[library_id] = time.monotonic() + self._USER_FIRST_SECONDS
                if blocker is not logged_for:
                    logged_for = blocker
                    logger.info("Job %s (%s) waits for job %s (%s) on the same %s", job.id, job.type, blocker.id,
                                blocker.type, "library" if job.takes or blocker.type in EXCLUSIVE_JOB_TYPES else "drive or face model")
                # The timeout only re-checks a cancel that raced the notify.
                self._changed.wait(timeout=1.0)
        if logged_for is not None:
            logger.info("Job %s (%s) starts after waiting %.1fs", job.id, job.type, time.monotonic() - waited)
        return True

    def _watch_for_stall(self, job: Job, thread_id: int, done_event: threading.Event) -> None:
        """One warning per silence: the job's phase, counts and current stack."""
        warned = None
        while not done_event.wait(_STALL_SECONDS / 4):
            seen = job.progress_at
            quiet = time.monotonic() - seen
            if quiet < _STALL_SECONDS or seen == warned:
                continue
            warned = seen
            frame = sys._current_frames().get(thread_id)
            logger.warning("Job %s (%s) has reported nothing for %.0fs (phase %s, %d/%d); it is at:\n%s",
                           job.id, job.type, quiet, job.phase, job.done, job.total,
                           "".join(traceback.format_stack(frame)) if frame else "(thread gone)")

    def _worker(
        self,
        job: Job,
        ctx: JobContext,
        runner: Callable[[JobContext], dict],
        cancel_event: threading.Event,
        done_event: threading.Event,
    ) -> None:
        loop = self._loop or asyncio.get_event_loop()
        if job.phase == WAITING:
            try:
                loop.call_soon_threadsafe(self._emit, job)  # the task bar shows it as waiting
            except RuntimeError:
                pass
            if not self._wait_turn(job, cancel_event):
                logger.info("Job %s (%s) cancelled before it started", job.id, job.type)
                job.finished_at = time.time()
                with self._changed:
                    job.state = "cancelled"
                    self._changed.notify_all()
                try:
                    loop.call_soon_threadsafe(self._emit, job)
                except RuntimeError:
                    pass
                done_event.set()
                return
        job.state = "running"
        started = job.progress_at = time.monotonic()
        threading.Thread(target=self._watch_for_stall, args=(job, threading.get_ident(), done_event),
                         daemon=True).start()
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
            with self._changed:
                self._changed.notify_all()
            logger.info("Job %s %s in %.1fs: %.500s", job.id, job.state, time.monotonic() - started,
                        job.error or job.result)
            ctx.log_steps()
            # `state` is written last on every path above so that any thread
            # observing a terminal state (e.g. an API request polling job
            # status) never sees it before result/error/finished_at are set.
            try:
                loop.call_soon_threadsafe(self._emit, job)
            except RuntimeError:
                pass  # loop closed (e.g. test teardown)
            done_event.set()
