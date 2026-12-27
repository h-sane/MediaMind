"""Phase 2 — always-on incremental ingest worker.

One daemon thread per lane, a lane being a drive's pictures or its videos, so that a long video
or a slow drive holds up nothing else. `LibraryWatcher` (core/watcher.py)
feeds it changed-path deltas via `enqueue()`; each lane drains its own in small batches
and calls `core.ingest.ingest_path` per file — the same per-file pipeline the
full-folder scans use (Phase 1), so incremental and full scans share one
implementation of "process a file". Idle (blocked on the queue) when nothing
changes => ~0 CPU/memory.

ponytail: a dict-backed queue + one lock/condvar, not a framework — coalescing
and backpressure are the only two behaviours worth custom code for; everything
else is a plain drain loop.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Iterable

from mediamind.core import folder_choices, foreground
from mediamind.core.drives import drive_key, read_workers
from mediamind.core.jobs import EXCLUSIVE_JOB_TYPES, JobManager
from mediamind.core.libraries import LibraryRegistry
from mediamind.core.scanner import KIND_VIDEO, kind_of
from mediamind.providers.base import FaceProvider
from mediamind.store.db import open_library_db

logger = logging.getLogger("mediamind.ingest_worker")


class _LazyProvider:
    """Loads the face model only when a file actually needs detection. A file the app just
    moved (faces cached by content hash) then costs no model load, so the library is busy for
    a moment instead of the ~10 s a load takes."""

    def __init__(self, get: Callable[[], FaceProvider | None]) -> None:
        self._get = get

    def __getattr__(self, name: str):
        return getattr(self._get(), name)


class IngestWorker:
    _MAX_QUEUE = 20_000  # backpressure ceiling; overflow drops-with-warn — the
    # next full/manual scan is the backstop that catches anything dropped.
    _BATCH = 64  # commit/report cadence
    _PROVIDER_IDLE_UNLOAD_S = 300.0  # unload the face model (0.5 to 1.1 GB) after 5 min idle
    _DEFER_BACKOFF_S = 2.0  # avoid busy-spinning while an exclusive job holds a library
    _WAIT_POLL_S = 5.0  # wake periodically on an empty queue so idle-unload still runs

    def __init__(
        self,
        registry: LibraryRegistry,
        job_manager: JobManager,
        *,
        provider_factory: Callable[[], FaceProvider] | None = None,
        provider_id: str | None = None,
        enabled: Callable[[], bool] = lambda: True,
        ingest_fn: Callable[..., object] | None = None,
        on_batch_done: Callable[..., None] | None = None,
        on_hashed: Callable[[str, list[str]], object] | None = None,
        only_new: Callable[[str, list[str]], list[str]] | None = None,
    ) -> None:
        self._registry = registry
        self._jm = job_manager
        self._provider_factory = provider_factory
        self._provider_id = provider_id
        self._enabled = enabled
        self._ingest_fn = ingest_fn  # injectable for tests; lazily resolved otherwise
        self._on_batch_done = on_batch_done
        self._only_new = only_new  # drops the files the index already knows from where they were before
        self._on_hashed = on_hashed  # its result is handed to on_batch_done as a third argument

        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._queue: "OrderedDict[tuple[str, str], tuple[str, bool]]" = OrderedDict()  # value: its lane
        self._stop = threading.Event()
        self._started = False
        self._lanes: dict[tuple[str, bool], threading.Thread] = {}
        self._done_lock = threading.Lock()  # arrivals are handled one batch at a time
        self.dropped_count = 0
        self._batches = 0  # running now
        self._working: list[list[str]] = []  # their files

        self._provider_lock = threading.Lock()
        self._provider: FaceProvider | None = None
        self._provider_last_used = 0.0

    def start(self) -> None:
        with self._cond:
            self._started = True
            for lane in set(self._queue.values()):
                self._start_lane(lane)

    def _start_lane(self, lane: tuple[str, bool]) -> None:
        if self._started and lane not in self._lanes:
            name = f"ingest-{'videos' if lane[1] else 'pictures'}-{len(self._lanes)}"
            self._lanes[lane] = threading.Thread(target=self._run, args=(lane,), name=name, daemon=True)
            self._lanes[lane].start()

    def _lane(self, library_id: str, path: str) -> tuple[str, bool]:
        lib = self._registry.get(library_id)
        return (drive_key(lib.root) if lib else "", kind_of(Path(path)) == KIND_VIDEO)

    def stop(self) -> None:
        self._stop.set()
        with self._cond:
            self._cond.notify_all()

    @property
    def queue_size(self) -> int:
        with self._lock:
            return len(self._queue)

    def enqueue(self, library_id: str, paths: Iterable[str | Path]) -> None:
        """Queue paths for ingest. Duplicate (library_id, path) pairs already
        pending are coalesced. Silently a no-op when auto-ingest is disabled —
        callers (the watcher) don't each need to re-check the setting."""
        if not self._enabled():
            return
        keyed = [(str(p), self._lane(library_id, str(p))) for p in paths]
        with self._cond:
            for p, lane in keyed:
                key = (library_id, p)
                if key in self._queue:
                    continue
                if len(self._queue) >= self._MAX_QUEUE:
                    self.dropped_count += 1
                    logger.warning("ingest queue full (%d) — dropping %s", self._MAX_QUEUE, p)
                    continue
                self._queue[key] = lane
                self._start_lane(lane)
            self._cond.notify_all()

    @property
    def busy(self) -> bool:
        with self._lock:
            return bool(self._queue) or self._batches > 0

    def pending(self) -> list[str]:
        """Files waiting for their turn or being taken in."""
        with self._lock:
            return [p for _, p in self._queue] + [p for group in self._working for p in group]

    def _drain_up_to(self, n: int, lane: tuple[str, bool] | None = None) -> list[tuple[str, str]]:
        def mine() -> list[tuple[str, str]]:
            return [key for key, its in self._queue.items() if lane is None or its == lane][:n]

        with self._cond:
            while not (batch := mine()) and not self._stop.is_set():
                self._cond.wait(timeout=self._WAIT_POLL_S)
                if not self._queue:
                    break  # nothing anywhere: the caller may unload the model
            for key in batch:
                del self._queue[key]
            return batch

    def _requeue(self, library_id: str, paths: list[str]) -> None:
        keyed = [(p, self._lane(library_id, p)) for p in paths]
        with self._cond:
            for p, lane in keyed:
                key = (library_id, p)
                if key not in self._queue and len(self._queue) < self._MAX_QUEUE:
                    self._queue[key] = lane
            self._cond.notify_all()

    @staticmethod
    def _by_library(batch: list[tuple[str, str]]) -> "OrderedDict[str, list[str]]":
        groups: "OrderedDict[str, list[str]]" = OrderedDict()
        for library_id, path in batch:
            groups.setdefault(library_id, []).append(path)
        return groups

    def _exclusive_active(self, library_id: str) -> bool:
        job = self._jm.running_for(library_id)
        return job is not None and job.type in EXCLUSIVE_JOB_TYPES

    def _get_provider(self) -> FaceProvider | None:
        with self._provider_lock:
            if self._provider is None and self._provider_factory is not None:
                self._provider = self._provider_factory()
                self._provider.prepare()
            self._provider_last_used = time.monotonic()
            return self._provider

    def _maybe_unload_provider(self) -> None:
        with self._provider_lock:
            if self._provider is not None and time.monotonic() - self._provider_last_used >= self._PROVIDER_IDLE_UNLOAD_S:
                self._provider = None  # drop the reference; GC frees the model

    def _resolve_ingest_fn(self):
        if self._ingest_fn is None:
            from mediamind.core.ingest import ingest_path  # deferred: Phase 1 module, not yet present at import time

            self._ingest_fn = ingest_path
        return self._ingest_fn

    def _process_batch(self, library_id: str, paths: list[str]) -> None:
        lib = self._registry.get(library_id)
        if lib is None:
            return  # library was removed after these paths were enqueued
        # The user may have set a folder aside since these paths were seen.
        skipped = folder_choices.unwatched_test(lib.root)
        paths = [p for p in paths if not skipped(p)]
        if not paths:
            return
        if self._only_new is not None:
            try:
                paths = self._only_new(library_id, paths)
            except Exception:
                logger.exception("ingest: moved files not recognised for library %s; reading them", library_id)
            if not paths:
                return
        # A copies-only folder never loads the model (lazy): hashing and the copy check need none.
        provider = _LazyProvider(self._get_provider) if self._provider_factory else None
        ingest_fn = self._resolve_ingest_fn()
        done: list[str] = []
        def watched(path: str) -> bool:
            return self._registry.faces_watched(lib.root / path)

        # The copy check must show before the model loads (~10 s), so files that need faces are
        # read twice: fingerprints first, then faces. A stop in between is made good by the
        # sweeper (core/faces/rescan.py).
        early = self._on_hashed is not None and provider is not None and any(map(watched, paths))
        checked: object = None

        count_lock = threading.Lock()
        read = [0]

        def work(share: list[str], detect: bool, ctx, phase: str) -> None:
            conn = open_library_db(lib.root)  # one per thread
            try:
                for path in share:
                    if self._stop.is_set():
                        break  # the rest is found again by the catch-up at the next start
                    foreground.wait_for_pages(5.0)
                    with count_lock:
                        ctx.report_progress(read[0], total[0], phase, detail=Path(path).name)
                    faces = watched(path)
                    if not (early and detect):
                        done.append(path)
                    try:
                        ingest_fn(
                            conn,
                            lib.root,
                            Path(path),
                            provider=provider if faces and detect else None,
                            provider_id=self._provider_id if faces and detect else None,
                            warm_thumbnail=detect or not faces,
                        )
                    except Exception:
                        # One bad file must never kill a batch (project-wide invariant).
                        logger.exception("ingest: failed for %s", path)
                    with count_lock:
                        read[0] += 1
            finally:
                conn.close()

        total = [0]

        def run(share: list[str], detect: bool, ctx, phase: str) -> None:
            read[0], total[0] = 0, len(share)
            # Several files at once: the waits on a drive overlap, and so do decoding and the model.
            workers = min(len(share), read_workers(lib.root))
            if workers <= 1:
                work(share, detect, ctx, phase)
            else:
                with ThreadPoolExecutor(workers, thread_name_prefix="ingest-file") as pool:
                    list(pool.map(lambda part: work(part, detect, ctx, phase), [share[n::workers] for n in range(workers)]))

        with self._jm.task(library_id, "ingest") as ctx:
            run(paths, not early, ctx, "new-files")
            if early and done:
                try:
                    ctx.report_progress(0, 0, "new-copies", detail="")
                    with self._done_lock:
                        checked = self._on_hashed(library_id, list(done))
                except Exception:
                    logger.exception("ingest: early copy check failed for library %s", library_id)
                run([p for p in done if watched(p)], True, ctx, "new-faces")
        if self._on_batch_done is not None and done:
            with self._done_lock:
                if checked is None:
                    self._on_batch_done(library_id, done)
                else:
                    self._on_batch_done(library_id, done, checked)

    def _run(self, lane: tuple[str, bool]) -> None:
        while not self._stop.is_set():
            # Only as many videos as are read at once: between rounds the lane can stop for a restart.
            batch = self._drain_up_to(read_workers(lane[0] + "/") if lane[1] else self._BATCH, lane)
            if not batch:
                self._maybe_unload_provider()
                continue
            deferred = False
            for library_id, group in self._by_library(batch).items():
                if self._exclusive_active(library_id) or self._jm.user_waits(library_id):
                    self._requeue(library_id, group)
                    deferred = True
                    continue
                with self._lock:
                    self._batches += 1
                    self._working.append(group)
                try:
                    self._process_batch(library_id, group)
                except Exception:
                    logger.exception("ingest: batch failed for library %s", library_id)
                finally:
                    with self._lock:
                        self._batches -= 1
                        self._working.remove(group)
            if deferred:
                self._stop.wait(self._DEFER_BACKOFF_S)
            self._maybe_unload_provider()
