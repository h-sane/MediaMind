"""Registry of libraries (folders the user has granted MediaMind).

The registry is a small JSON file in the app data dir. It stores only
*pointers* to libraries — all per-library data lives inside the library's own
`.mediamind/` folder, so a library remains portable and the registry can
always be rebuilt by re-adding folders.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

from mediamind.config import app_data_dir, replace_file
from mediamind.core import folder_choices
from mediamind.core.concurrency import TIMED_OUT, run_with_timeout

REGISTRY_FILENAME = "libraries.json"

# Resolving/stat-ing the path being registered is blocking I/O with no other
# bound on its time: on a wedged network share or a locked encrypted-drive
# vault (Cryptomator/WinFsp), `resolve()`/`is_dir()` can hang for the OS
# network timeout — long enough that the HTTP client (Files' 100s default)
# times out the whole POST /v1/libraries. Cap it, same pattern the scanner
# uses for every other blocking filesystem call (core.concurrency).
_ADD_PROBE_TIMEOUT_SECONDS = 10.0


@dataclass
class Library:
    id: str
    path: str
    name: str
    # New files here (and in every subfolder) are checked as they arrive. Off for folders that
    # were only scanned; the user turns it on (docs/WATCHDOG_PLAN.md D1).
    watched: bool = False
    # Arrivals here also get their faces found, matched and filed. Off: copies only, so strangers
    # in a Downloads folder never reach Suggestions. Only the after-scan prompt starts it on.
    watch_faces: bool = False
    # "inbox": pictures arrive here and get sorted out into people's folders (Downloads, Telegram).
    # "people": people's pictures are kept here. None: not said; core/folder_role.py guesses.
    role: str | None = None

    @property
    def root(self) -> Path:
        return Path(self.path)


def _drive_root(path: Path) -> Path:
    """ "D:" (as the app sends a whole drive) is the drive itself, not Windows' current folder on it."""
    return Path(path.drive + "\\") if path.drive and not path.root else path


class ScratchFolderError(ValueError):
    """A test or temporary folder offered to the user's real library."""


def scratch_reason(root: Path) -> str | None:
    """Why `root` may not join the real library; None when it may. Pictures in a temporary folder or
    a code project are test material, and their faces would mix with the user's own people. A
    MediaMind started with its own data folder (tests, the test app) takes anything."""
    if os.environ.get("MEDIAMIND_DATA_DIR"):
        return None
    if root.is_relative_to(Path(tempfile.gettempdir()).resolve()):
        return "it is a temporary folder"
    if any(os.path.exists(folder / ".git") for folder in (root, *root.parents)):
        return "it is inside a code project"
    return None


class LibraryRegistry:
    def __init__(self, registry_path: Path | None = None):
        self._path = registry_path or (app_data_dir() / REGISTRY_FILENAME)
        self._cache: dict[str, Library] = {}
        self._loaded_mtime: int | None = None
        # When this process turned a folder's watch on. Not saved: a later start counts from itself.
        self.watched_since: dict[str, float] = {}
        # One thread at a time reads the file in or changes the list: a reload on another thread
        # replaced the list halfway through a change, which was then saved without it.
        self._lock = threading.RLock()
        self._load()

    @property
    def _libraries(self) -> dict[str, Library]:
        """The app and the `mediamind` CLI share this file, so a change saved by the
        other process is picked up before every read or change here."""
        # ponytail: last writer wins if both save in the same instant; a file lock if that ever bites.
        with self._lock:
            try:
                mtime = os.stat(self._path).st_mtime_ns
            except OSError:
                mtime = None
            if mtime != self._loaded_mtime:
                self._load()
            return self._cache

    def _load(self) -> None:
        try:
            mtime = os.stat(self._path).st_mtime_ns
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self._cache, self._loaded_mtime = {}, None
            return
        except (json.JSONDecodeError, OSError):
            # A corrupt or momentarily locked registry must never block the app, nor empty
            # the list it would save next: keep what was loaded and retry on the next read.
            return
        cache = {}
        for item in data.get("libraries", []):
            # Folders watched before the faces switch existed had faces on; they keep it.
            item.setdefault("watch_faces", bool(item.get("watched")))
            lib = Library(**item)
            cache[lib.id] = lib
        self._cache, self._loaded_mtime = cache, mtime

    def _save(self) -> None:
        payload = {"libraries": [asdict(lib) for lib in self._libraries.values()]}
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        replace_file(tmp, self._path)
        self._loaded_mtime = os.stat(self._path).st_mtime_ns

    def list(self) -> list[Library]:
        return sorted(self._libraries.values(), key=lambda lib: lib.name.lower())

    def get(self, library_id: str) -> Library | None:
        return self._libraries.get(library_id)

    def add(self, path: Path) -> Library:
        path = _drive_root(path)
        # Fast idempotent path: an already-registered folder (the common case
        # when the UI re-scans a known folder) is returned without touching the
        # filesystem at all, so a momentarily-wedged mount can never hang a
        # re-add. Stored paths are already resolved; the UI sends the resolved
        # path back, so this string match hits the hot path.
        raw = str(path)
        for lib in self._libraries.values():
            if lib.path == raw:
                return lib

        def _probe() -> Path | None:
            r = path.expanduser().resolve()
            return r if r.is_dir() else None

        outcome = run_with_timeout(_probe, _ADD_PROBE_TIMEOUT_SECONDS)
        if outcome is TIMED_OUT:
            raise NotADirectoryError(f"{path} (unreachable — timed out after {_ADD_PROBE_TIMEOUT_SECONDS:.0f}s)")
        if outcome is None:
            raise NotADirectoryError(str(path))
        root = outcome
        with self._lock:
            for lib in self._libraries.values():
                if Path(lib.path) == root:
                    return lib  # already registered — idempotent
            reason = scratch_reason(root)
            if reason:
                raise ScratchFolderError(f"{root.name} was not added to your library: {reason}. "
                                         "Use MediaMind (test) for it.")
            lib = Library(id=uuid.uuid4().hex[:12], path=str(root), name=root.name)
            self._libraries[lib.id] = lib
            self._save()
            return lib

    def set_watched(self, library_id: str, watched: bool, faces: bool | None = None) -> Library | None:
        """`faces` None keeps the folder's faces setting as it was."""
        with self._lock:
            lib = self._libraries.get(library_id)
            if lib is None:
                return None
            faces = lib.watch_faces if faces is None else faces
            if watched and not lib.watched:
                self.watched_since[library_id] = time.time()
            if lib.watched != watched or lib.watch_faces != faces:
                lib.watched, lib.watch_faces = watched, faces
                self._save()
            return lib

    def set_role(self, library_id: str, role: str | None) -> Library | None:
        with self._lock:
            lib = self._libraries.get(library_id)
            if lib is None:
                return None
            if lib.role != role:
                lib.role = role
                self._save()
            return lib

    def find(self, path: Path) -> Library | None:
        """The library registered at exactly this folder (no filesystem access)."""
        path = _drive_root(path)
        return next((lib for lib in self._libraries.values() if lib.root == path), None)

    def watched_above(self, path: Path) -> Library | None:
        """The nearest watched library that contains `path` (not `path` itself) and whose watch
        doesn't leave it out (core/folder_choices.py)."""
        path = _drive_root(path)
        above = [lib for lib in self._libraries.values()
                 if lib.watched and lib.root != path and path.is_relative_to(lib.root)
                 and not folder_choices.unwatched_test(lib.root)(path)]
        return max(above, key=lambda lib: len(lib.root.parts), default=None)

    def faces_watched(self, path: Path) -> bool:
        """Whether a file arriving at `path` gets its faces found: the switch of the nearest
        watched folder holding it (itself included). The watcher reports a nested watched folder's
        files under the outermost one, so this, not that library's own switch, decides."""
        path = _drive_root(path)
        if folder_choices.duplicates_only_at(path) is not None:
            return False
        holders = [lib for lib in self._libraries.values() if lib.watched and path.is_relative_to(lib.root)
                   and not folder_choices.unwatched_test(lib.root)(path)]
        nearest = max(holders, key=lambda lib: len(lib.root.parts), default=None)
        return bool(nearest and nearest.watch_faces)

    def watched_below(self, path: Path) -> list[Library]:
        """Watched libraries inside `path` (not `path` itself), by name."""
        path = _drive_root(path)
        return sorted((lib for lib in self._libraries.values()
                       if lib.watched and lib.root != path and lib.root.is_relative_to(path)),
                      key=lambda lib: lib.name.lower())

    def remove(self, library_id: str) -> bool:
        """Unregister only. Never touches the folder or its contents."""
        with self._lock:
            if library_id in self._libraries:
                del self._libraries[library_id]
                self._save()
                return True
            return False
