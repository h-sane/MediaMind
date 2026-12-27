"""Phase 8 (poll) + Phase 2/V4 (real FS events) — filesystem watcher / auto-ingest.

Watches the libraries the user marked as watched (`Library.watched`; a watched folder covers
its subfolders, so a watched library inside another watched one gets no watch of its own) and,
when its set of media files changes
(new/modified), fires a callback with the *delta* of changed paths so the app
can incrementally ingest just those files (`core.ingest_worker.IngestWorker`)
instead of re-running a whole-folder scan.

Two detection mechanisms, selected per library root:

- **Native events** (default): a single shared `watchdog` `Observer` schedules
  a recursive watch per library root (`ReadDirectoryChangesW` on Windows,
  `inotify` on Linux, `FSEvents` on macOS). Changes are known the instant the
  OS reports them — no walking, ~0 CPU while idle.
- **Poll fallback**: for a root where scheduling the native watch fails (some
  network drives / virtual filesystems don't support it), this library falls
  back to the original snapshot-diff poll loop. This is the exact mechanism
  the watcher used before `watchdog` was added — kept verbatim as the
  fallback rather than deleted.

Both paths debounce ("settle across one extra tick") and then hand each changed
path to a `SettleTracker` (core/watcher_settle.py): it is reported through
`on_change` only once its size has been unchanged for 2 s and it opens for
reading, so a download or copy still in progress is never touched. A path that
vanishes while waiting is dropped; one that stays unsettled for ten minutes
keeps waiting and is logged once. Partial-download names (`.crdownload`,
`.part`, `.tmp`) are not media kinds, so the final rename (`on_moved`, dest
path) is what arrives. The first time a library is seen the poll path only
baselines it (no fire) — pre-existing files aren't "new".

Catch-up (D7, D13): the first time a watched library is seen in this process
(app start, or the watch turned on) and each time its root comes back after
being unreachable, one background listing compares the folder with the
library's index and sends anything unknown or changed through the settle
check. A library whose index has no files yet (never scanned) is only
baselined, so turning a watch on never face-scans a folder's whole history.
An unreachable root or index is retried a minute later; two catch-ups of one
library never run at once.

ponytail: the native path only catches a *synchronous* `schedule()` failure
(bad/unsupported path) and falls back to polling for that root; an observer
that starts fine but errors later (e.g. a network drive unmounted mid-run)
keeps its native registration with no further events until process restart.
Full per-root health-checking is a heavier watchdog integration than this
pass needs — the periodic manual/full scan remains the backstop either way.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import Callable

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from mediamind.config import LIBRARY_DATA_DIRNAME
from mediamind.core import folder_choices
from mediamind.core.discovery import fixed_drive_roots
from mediamind.core.libraries import Library, LibraryRegistry
from mediamind.core.reachability import is_root_reachable
from mediamind.core.scanner import MEDIA_KINDS, is_noise_dir, kind_of, scan_folder
from mediamind.core.watcher_settle import SETTLE_SECONDS, SettleTracker, catch_up_delta

logger = logging.getLogger("mediamind.watcher")

DEFAULT_INTERVAL_SECONDS = 60.0  # poll-fallback cadence: each poll re-lists the whole folder
_NATIVE_DEBOUNCE_SECONDS = 1.5  # settle window for native FS events
_NATIVE_FLUSH_TICK_SECONDS = 1.0  # how often the debounce buffer is checked
_CLOCK_STEP_SECONDS = 0.05  # a file's date can lag the clock by one step (16 ms on Windows)
_CATCH_UP_RETRY_SECONDS = 60.0  # after a catch-up that could not reach the folder or its index


class _WatchdogHandler(FileSystemEventHandler):
    """Records changed media paths for one library into the watcher's
    debounce buffer. All filtering (directories, `.mediamind`, non-media)
    happens here so the buffer only ever holds paths worth ingesting."""

    def __init__(self, watcher: "LibraryWatcher", lib: Library) -> None:
        self._watcher = watcher
        self._lib = lib

    def _record(self, raw_path: str, is_directory: bool, landed: bool = False) -> None:
        if is_directory:
            return
        path = Path(raw_path)
        if LIBRARY_DATA_DIRNAME in path.parts or any(is_noise_dir(part) for part in path.parts):
            return  # e.g. our own thumbnail-cache writes under .mediamind
        if kind_of(path) not in MEDIA_KINDS or folder_choices.unwatched_test(self._lib.root)(path):
            return
        if landed:
            self._watcher._mark_landed(self._lib.id, str(path))
        self._watcher._mark_dirty(self._lib.id, str(path))

    def on_created(self, event) -> None:
        self._record(event.src_path, event.is_directory, landed=True)

    def on_modified(self, event) -> None:
        self._record(event.src_path, event.is_directory)

    def on_moved(self, event) -> None:
        self._record(event.dest_path, event.is_directory, landed=True)


# Tier-3 ("system" mode) path-part exclusions, on top of the library handler's
# existing name-based filter — cache/temp folders churn constantly and are
# never user media, and this fires on every raw OS event across whole drives
# so it must stay a cheap set-membership check.
_DISCOVERY_EXTRA_EXCLUDE = {
    "appdata",
    "temp",
    "cache",
    "caches",
    "cache_data",
    "gpucache",
    "code cache",
    "$winreagent",
    "recovery",
}


class _DiscoveryHandler(FileSystemEventHandler):
    """Tier-3 ("system" mode) handler for whole-drive watches: tallies which
    *unregistered* folders have new media, nothing more. Kept separate from
    `_WatchdogHandler` rather than extended from it — it has a different job
    (a cheap per-folder count vs. per-library dirty-path tracking for a real
    ingest run) and keeping the hot per-event path small and separate is
    easier to reason about than branching one handler two ways."""

    def __init__(self, watcher: "LibraryWatcher") -> None:
        self._watcher = watcher

    def _record(self, raw_path: str, is_directory: bool) -> None:
        if is_directory or not self._watcher._mode() == "system":
            return
        path = Path(raw_path)
        if LIBRARY_DATA_DIRNAME in path.parts or any(is_noise_dir(part) for part in path.parts):
            return
        if any(part.lower() in _DISCOVERY_EXTRA_EXCLUDE for part in path.parts):
            return
        if kind_of(path) not in MEDIA_KINDS:
            return
        if self._watcher._under_registered_root(path):
            return  # that library's own _WatchdogHandler already handles it
        self._watcher._mark_discovery_dirty(str(path.parent))

    def on_created(self, event) -> None:
        self._record(event.src_path, event.is_directory)

    def on_modified(self, event) -> None:
        self._record(event.src_path, event.is_directory)

    def on_moved(self, event) -> None:
        self._record(event.dest_path, event.is_directory)


class LibraryWatcher:
    def __init__(
        self,
        registry: LibraryRegistry,
        on_change: Callable[[Library, list[str]], None],
        *,
        mode: Callable[[], str] = lambda: "libraries",
        on_discovery: Callable[[str], None] = lambda folder: None,
        interval: float = DEFAULT_INTERVAL_SECONDS,
        settle_seconds: float = SETTLE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        on_downloading: Callable[[list[str]], None] = lambda paths: None,
    ) -> None:
        self._on_downloading = on_downloading
        self._registry = registry
        self._on_change = on_change
        self._mode = mode
        self._on_discovery = on_discovery
        self._interval = interval
        self._clock = clock
        self._settle = SettleTracker(settle_seconds, clock)
        self._caught_up: set[str] = set()  # watched libraries listed against their index since their root last answered
        self._catching: set[str] = set()  # catch-ups running now
        # Files a catch-up found (normcased): they may be old files an interrupted first scan never
        # reached, so they are never filed by themselves (take_caught_up).
        self._caught_up_paths: set[str] = set()
        self._watching_since: dict[str, float] = {}  # library -> when its watch began, by the clock files are dated with
        self._landed: dict[str, set[str]] = {}  # library -> files seen to arrive before its catch-up is done (normcased)
        self._caught_up_lock = threading.Lock()
        self._catching_up = threading.Lock()
        self._catchup_retry_at: dict[str, float] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._at_start: set[str] = set()  # watched when the app started, not compared with their index yet

        # Poll-fallback state (unchanged from the original Phase 8 poll loop).
        self._snapshots: dict[str, dict[str, float]] = {}
        self._pending: dict[str, dict[str, float]] = {}
        self._last_delta: dict[str, list[str]] = {}

        # Native-event state.
        self._observer: Observer | None = None
        self._attempted_native: set[str] = set()
        self._native_roots: set[str] = set()
        self._lib_watches: dict[str, object] = {}  # lib_id -> ObservedWatch, for unscheduling
        # Libraries whose native watch could not be scheduled while reachable: polled instead.
        self._poll_roots: set[str] = set()
        self._reported_unreachable: set[str] = set()
        self._native_lock = threading.Lock()
        self._native_dirty: dict[str, dict[str, float]] = {}  # lib_id -> {path: last_event_time}

        # Tier-3 ("system" mode) discovery state.
        self._drive_watches: dict[str, object] = {}  # drive root -> ObservedWatch, for unscheduling
        self._discovery_dirty: dict[str, float] = {}  # folder -> last_event_time
        self._discovery_lock = threading.Lock()

    def start(self) -> None:
        if self._thread is not None:
            return
        try:
            self._observer = Observer()
            self._observer.start()
        except Exception:
            logger.exception("watcher: native observer unavailable — all libraries will use polling")
            self._observer = None
        self._at_start = {lib.id for lib in self._watched()}
        self._watching_since = dict.fromkeys(self._at_start, time.time())
        self._thread = threading.Thread(target=self._loop, name="library-watcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._observer is not None:
            try:
                self._observer.stop()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Native-event scheduling
    # ------------------------------------------------------------------

    def _watched(self) -> list[Library]:
        """Watched libraries that need a watch of their own: not inside another watched one."""
        return [lib for lib in self._registry.list()
                if lib.watched and self._registry.watched_above(lib.root) is None]

    def _ensure_watches(self) -> None:
        live_ids = set()
        for lib in self._watched():
            live_ids.add(lib.id)
            self._watching_since.setdefault(lib.id, self._registry.watched_since.get(lib.id, time.time()))
            if lib.id in self._attempted_native:
                continue
            if self._schedule_native(lib):
                self._attempted_native.add(lib.id)
        for lib_id in (self._attempted_native | self._native_roots | self._poll_roots) - live_ids:
            watch = self._lib_watches.pop(lib_id, None)
            if watch is not None and self._observer is not None:
                try:
                    self._observer.unschedule(watch)
                except Exception:
                    pass
            self._native_roots.discard(lib_id)
            self._poll_roots.discard(lib_id)
            self._attempted_native.discard(lib_id)
            with self._native_lock:
                self._native_dirty.pop(lib_id, None)
            self._settle.drop(lib_id)
            self._caught_up.discard(lib_id)
            self._catchup_retry_at.pop(lib_id, None)
            self._watching_since.pop(lib_id, None)
            with self._caught_up_lock:
                self._landed.pop(lib_id, None)

        self._ensure_catch_up(self._watched())
        self._ensure_drive_watches()

    def _ensure_catch_up(self, libs: list[Library]) -> None:
        now = self._clock()
        for lib in libs:
            if not is_root_reachable(lib.root):
                self._caught_up.discard(lib.id)  # catches up again when it answers
                self._watching_since[lib.id] = time.time()  # what lands there meanwhile is not seen landing
                continue
            if lib.id in self._caught_up or lib.id in self._catching or now < self._catchup_retry_at.get(lib.id, 0.0):
                continue
            self._catching.add(lib.id)
            self._start_catch_up(lib)

    def look_again(self) -> None:
        """What is watched changed inside a watched folder: compare them with their index once more."""
        now = time.time()  # a file that came while its folder was left out is not a new arrival
        self._watching_since = {lib_id: now for lib_id in self._watching_since}
        self._caught_up.clear()

    def _start_catch_up(self, lib: Library) -> None:
        threading.Thread(target=self._catch_up, args=(lib,), name="watcher-catch-up", daemon=True).start()

    def _catch_up(self, lib: Library) -> None:
        try:
            try:
                # One folder at a time: ten at once kept the engine from answering for 15 s after a
                # start. A drive that hangs holds the others up for a minute, not for good.
                mine = self._catching_up.acquire(timeout=60)
                try:
                    delta = catch_up_delta(lib.root)
                finally:
                    if mine:
                        self._catching_up.release()
            except Exception:
                logger.exception("watcher: catch-up failed for %s", lib.path)
                delta = None
            current = self._registry.get(lib.id)
            if current is None or not current.watched:
                return
            if delta is None:
                self._catchup_retry_at[lib.id] = self._clock() + _CATCH_UP_RETRY_SECONDS
                return
            before = [p for p in delta if not self._came_since(lib.id, p)]
            with self._caught_up_lock:
                self._caught_up.add(lib.id)
                landed = self._landed.pop(lib.id, set())
                self._caught_up_paths.update({os.path.normcase(p) for p in before} - landed)
            if delta:
                logger.info("watcher: %s: %d files arrived while MediaMind was not watching, %d since", lib.path,
                            len(before), len(delta) - len(before))
                self._settle.hold(lib.id, delta)
        finally:
            self._catching.discard(lib.id)

    def _came_since(self, library_id: str, path: str) -> bool:
        """Whether the file was put there after the watch began: new, though the catch-up met it
        before the watch did. Its own date says nothing, a copy keeps the old one."""
        since = self._watching_since.get(library_id)
        try:
            st = os.stat(path)
        except OSError:
            return False
        put_there = getattr(st, "st_birthtime", st.st_ctime)  # Windows: st_ctime is when it was made here
        return since is not None and put_there >= since - _CLOCK_STEP_SECONDS

    def _mark_landed(self, library_id: str, path: str) -> None:
        """A file made or moved here under the watch's eyes (a move keeps the day the file was made)."""
        key = os.path.normcase(path)
        with self._caught_up_lock:
            self._caught_up_paths.discard(key)
            if library_id not in self._caught_up:
                self._landed.setdefault(library_id, set()).add(key)

    def _ensure_drive_watches(self) -> None:
        if self._observer is None:
            return
        if self._mode() != "system":
            if self._drive_watches:
                for watch in self._drive_watches.values():
                    try:
                        self._observer.unschedule(watch)
                    except Exception:
                        pass
                self._drive_watches.clear()
            return
        wanted = set(fixed_drive_roots())
        for root in wanted - self._drive_watches.keys():
            try:
                watch = self._observer.schedule(_DiscoveryHandler(self), root, recursive=True)
                self._drive_watches[root] = watch
            except Exception:
                logger.warning("watcher: native events unavailable for drive %s", root)
        for root in self._drive_watches.keys() - wanted:
            try:
                self._observer.unschedule(self._drive_watches.pop(root))
            except Exception:
                self._drive_watches.pop(root, None)

    def _under_registered_root(self, path: Path) -> bool:
        for lib in self._registry.list():
            try:
                path.relative_to(lib.root)
                return True
            except ValueError:
                continue
        return False

    def _mark_discovery_dirty(self, folder: str) -> None:
        with self._discovery_lock:
            self._discovery_dirty[folder] = time.monotonic()

    def _schedule_native(self, lib: Library) -> bool:
        """True once the library has its watch (native, or polling where native events can't
        work). False while its root doesn't answer: tried again on a later tick (the probe is
        cached for a minute), so a root that was only busy is watched natively once it answers
        and is never re-walked every few seconds by the poll fallback."""
        if self._observer is None:
            self._poll_roots.add(lib.id)
            return True
        if not is_root_reachable(lib.root):
            if lib.id not in self._reported_unreachable:
                self._reported_unreachable.add(lib.id)
                logger.warning("watcher: %s unreachable — will watch it once it answers", lib.path)
            return False
        if lib.id in self._reported_unreachable:
            self._reported_unreachable.discard(lib.id)
            logger.info("watcher: %s answers again", lib.path)
        try:
            self._lib_watches[lib.id] = self._observer.schedule(_WatchdogHandler(self, lib), str(lib.root), recursive=True)
            self._native_roots.add(lib.id)
        except Exception:
            logger.warning("watcher: native events unavailable for %s — falling back to polling", lib.path)
            self._poll_roots.add(lib.id)
        return True

    def _mark_dirty(self, library_id: str, path: str) -> None:
        with self._native_lock:
            self._native_dirty.setdefault(library_id, {})[path] = time.monotonic()

    def _flush_native(self) -> None:
        now = time.monotonic()
        debounced: dict[str, list[str]] = {}
        with self._native_lock:
            for lib_id, dirty in list(self._native_dirty.items()):
                quiet = [p for p, t in dirty.items() if now - t >= _NATIVE_DEBOUNCE_SECONDS]
                for p in quiet:
                    dirty.pop(p, None)
                if not dirty:
                    self._native_dirty.pop(lib_id, None)
                if quiet:
                    debounced[lib_id] = quiet
        for lib_id, paths in debounced.items():
            self._settle.hold(lib_id, paths)
        self._deliver_settled()

        self._flush_discovery()

    def changing(self, within: float) -> bool:
        """Whether files are arriving in a watched folder right now (or did in the last `within` seconds)."""
        with self._native_lock:
            if self._native_dirty:
                return True
        return self._settle.changing(within)

    def arriving(self) -> list[str] | None:
        """Files seen and not yet handed on. None: not known yet, a folder watched at the start has
        still to be compared with its index (files may have been moved while the app was closed)."""
        self._at_start -= self._caught_up | set(self._catchup_retry_at)
        if any(lib.id in self._at_start and is_root_reachable(lib.root) for lib in self._watched()):
            return None
        with self._native_lock:
            dirty = [p for held in self._native_dirty.values() for p in held]
        return dirty + self._settle.held()

    def downloading(self) -> list[tuple[str, str, int]]:
        """(library, path, size so far) of the files known to be still downloading, each once."""
        return list({os.path.normcase(p): (lib_id, p, size) for lib_id, p, size in self._settle.arriving()}.values())

    def wait_for(self, root: Path, paths: list[str]) -> None:
        """A scan of `root` left these out because they are still downloading. In a folder that is
        not watched they are only listed until they are whole."""
        lib = self._registry.watched_above(root) or self._registry.find(root)
        if lib is not None:
            self._settle.hold(lib.id, paths)

    def take_caught_up(self, paths: list[str]) -> set[str]:
        """Which of `paths` a catch-up found (normcased), forgotten as they are handed out."""
        with self._caught_up_lock:
            found = {k for k in map(os.path.normcase, paths) if k in self._caught_up_paths}
            self._caught_up_paths -= found
        return found

    def _deliver_settled(self) -> None:
        settled = self._settle.release()
        if started := self._settle.take_newly_arriving():
            logger.info("watcher: %d files are still downloading; each is read once it is whole", len(started))
            self._on_downloading(started)
        for lib_id, paths in settled.items():
            lib = self._registry.get(lib_id)
            if lib is not None and lib.watched:
                logger.info("watcher: %s changed (%d files) — auto-ingesting", lib.path, len(paths))
                self._on_change(lib, paths)

    def _flush_discovery(self) -> None:
        now = time.monotonic()
        settled: list[str] = []
        with self._discovery_lock:
            for folder, t in list(self._discovery_dirty.items()):
                if now - t >= _NATIVE_DEBOUNCE_SECONDS:
                    settled.append(folder)
                    self._discovery_dirty.pop(folder, None)
        for folder in settled:
            self._on_discovery(folder)

    # ------------------------------------------------------------------
    # Poll fallback (original Phase 8 mechanism)
    # ------------------------------------------------------------------

    def _snapshot(self, lib: Library) -> dict[str, float]:
        snap: dict[str, float] = {}
        skipped = folder_choices.unwatched_test(lib.root)
        for f in scan_folder(lib.root):
            if f.is_media and not skipped(f.path):
                snap[str(f.path)] = f.mtime
        return snap

    def poll_once(self) -> list[Library]:
        """One detection pass over every watched library that isn't natively watched
        (or hasn't attempted native scheduling — e.g. driven directly in
        tests without `start()`). Returns the libraries whose media set
        changed and has now settled (debounced) — ready to re-scan. Pure of
        any side effect beyond its own snapshot bookkeeping, so it can be
        driven deterministically in tests."""
        fired: list[Library] = []
        live_ids = set()
        for lib in self._watched():
            live_ids.add(lib.id)
            if lib.id in self._native_roots:
                continue  # natively watched — polling it too would be redundant work
            if self._observer is not None and lib.id not in self._poll_roots:
                continue  # waiting for its root to answer, then watched natively
            if not is_root_reachable(lib.root):
                continue  # offline network/vault root — don't hammer it every poll
            try:
                snap = self._snapshot(lib)
            except Exception:
                logger.exception("watcher: snapshot failed for %s", lib.path)
                continue
            prev = self._snapshots.get(lib.id)
            if prev is None:
                self._snapshots[lib.id] = snap  # baseline only — pre-existing files aren't "new"
                continue
            if snap != prev:
                if self._pending.get(lib.id) == snap:
                    # Stable across two polls — the change has settled.
                    changed = [p for p, mtime in snap.items() if prev.get(p) != mtime]
                    self._last_delta[lib.id] = changed
                    self._snapshots[lib.id] = snap
                    self._pending.pop(lib.id, None)
                    fired.append(lib)
                else:
                    self._pending[lib.id] = snap  # still moving; wait one more poll
            else:
                self._pending.pop(lib.id, None)
        # Drop state for libraries that were unregistered or are no longer watched.
        for gone in [i for i in self._snapshots if i not in live_ids]:
            self._snapshots.pop(gone, None)
            self._pending.pop(gone, None)
            self._last_delta.pop(gone, None)
        return fired

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------

    def _loop(self) -> None:
        next_poll = 0.0
        while not self._stop.is_set():
            try:
                self._ensure_watches()
                now = time.monotonic()
                if now >= next_poll:
                    next_poll = now + self._interval
                    for lib in self.poll_once():
                        paths = self._last_delta.get(lib.id, [])
                        self._settle.hold(lib.id, paths)
                self._flush_native()
            except Exception:
                logger.exception("watcher: loop failed")
            self._stop.wait(min(self._interval, _NATIVE_FLUSH_TICK_SECONDS))
