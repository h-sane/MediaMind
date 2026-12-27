"""Ignore a whole folder or only the faces in it, and bring one back (the choices themselves:
core/folder_choices.py).

Ignoring takes every record of the folder's files out of every index that has them: faces, people's
counts, questions, copies. Nothing on disk changes, and a copy of the same picture outside the
folder keeps everything. The records are kept aside (store/parked_files.py); bringing the folder
back puts them back, and the scan that follows finds the faces again without reading the files.
A folder kept for duplicates only loses its faces and people that way and keeps the rest.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

from mediamind.config import app_data_dir, replace_file
from mediamind.core import folder_choices, unknown_faces
from mediamind.core.concurrency import TIMED_OUT, run_with_timeout
from mediamind.core.safety import is_junction
from mediamind.core.scanner import is_noise_dir
from mediamind.store import fingerprints, parked_files
from mediamind.store import global_people as gp_store
from mediamind.store.db import LibraryOffline, library_index_exists, open_library_db

logger = logging.getLogger("mediamind.ignored")

PENDING = "folder_choices_pending.json"  # folders chosen for while a job worked there
_pending_lock = threading.Lock()


def _relative(path: str, root: str) -> str | None:
    """`path` inside `root` ("" when it is the same or holds it), None when neither holds the other."""
    p, r = folder_choices.key(path), folder_choices.key(root)
    if p == r or r.startswith(p.rstrip("\\/") + os.sep):
        return ""
    base = r.rstrip("\\/") + os.sep
    return os.path.normpath(path)[len(base):].replace("\\", "/") if p.startswith(base) else None


def not_left_out(root: Path, files: list) -> list:
    """What the check that starts with a watch reads: every scanned file but the new ones in folders
    left out of that watch. Those already known stay in, or the scan would take them for gone."""
    top = root.expanduser().resolve()  # as scan_folder names its files
    left_out = folder_choices.unwatched_test(top)
    if not any(left_out(f.path) for f in files):
        return files
    with closing(open_library_db(root)) as conn:
        known = {r["path"] for r in conn.execute("SELECT path FROM files")}
    return [f for f in files if not left_out(f.path) or f.path.relative_to(top).as_posix() in known]


def holding(registry, folder: str) -> list:
    """Registered folders that hold `folder` or lie inside it."""
    return [lib for lib in registry.list() if _relative(folder, str(lib.root)) is not None]


def place_of(registry, path: str | Path) -> Path:
    """The folder as scans name it: a registered one as it is stored, another with its drive letter
    or link followed, the way registering it would."""
    lib = registry.find(Path(path))
    if lib is not None:
        return lib.root
    root = run_with_timeout(lambda: Path(path).expanduser().resolve(), 10.0)
    if root is TIMED_OUT:
        raise NotADirectoryError(f"{path} didn't answer")
    return root


def listing(registry, path: str | Path) -> dict:
    """The folders inside `path` to choose from: those directly in it, and any further down that
    were set aside. `files` is how many MediaMind knows, None when it was never scanned."""
    root = place_of(registry, path)

    def _names() -> list[str] | None:
        try:
            with os.scandir(root) as entries:
                return [e.name for e in entries if e.is_dir(follow_symlinks=False) and not is_junction(e)
                        and not is_noise_dir(e.name)]
        except OSError:
            return None

    names = run_with_timeout(_names, 30.0)
    if names is TIMED_OUT or names is None:
        raise NotADirectoryError(f"{root.name or root} can't be opened. Its drive may be away or busy.")
    rels = {folder_choices.key(n): n for n in names}
    for p in (p for chosen in folder_choices.under(root) for p in chosen):
        rel = _relative(p, str(root))
        rels.setdefault(folder_choices.key(rel), rel)

    lib = max((lib for lib in registry.list() if root.is_relative_to(lib.root)),
              key=lambda lib: len(lib.root.parts), default=None)
    counts: dict[str, int] = {}
    if lib is not None and library_index_exists(lib.root):
        inside = root.relative_to(lib.root).as_posix()
        start = "" if inside == "." else inside.casefold() + "/"
        with closing(open_library_db(lib.root)) as conn:
            for (p,) in conn.execute("SELECT path FROM files"):
                if p.casefold().startswith(start):
                    # Every folder on the way down: one set aside further in has a count too.
                    parts = p[len(start):].split("/")[:-1]
                    for n in range(1, len(parts) + 1):
                        at = os.path.normcase("/".join(parts[:n]))
                        counts[at] = counts.get(at, 0) + 1
    with closing(gp_store.open_global_db()) as gp:
        owners = {folder_choices.key(g.primary_location): g.name
                  for g in gp_store.list_global_persons(gp) if g.primary_location}
    is_ignored, not_watched, no_faces = (
        folder_choices.ignored_test(), folder_choices.unwatched_test(root), folder_choices.no_faces_test())
    folders = [{"path": rel, "name": rel, "ignored": is_ignored(root / rel), "watched": not not_watched(root / rel),
                "duplicates_only": no_faces(root / rel) and not is_ignored(root / rel),
                "files": counts.get(key), "person": owners.get(folder_choices.key(root / rel))}
               for key, rel in rels.items()]
    own = registry.find(root)
    return {"path": str(root), "name": root.name or str(root), "library_id": own.id if own else None,
            "watched": bool(own and own.watched), "ignored_by": folder_choices.ignored_at(root),
            "watched_for_faces": bool(own and own.watched and own.watch_faces),
            "duplicates_only_by": folder_choices.duplicates_only_at(root),
            "folders": sorted(folders, key=lambda f: f["name"].casefold())}


def folders_in(root: Path, rels: list[str]) -> list[str]:
    """These folders of `root` ("" is `root` itself), as absolute paths. ValueError for anything
    that would lead out of it."""
    out = []
    for rel in rels:
        parts = [p for p in rel.replace("\\", "/").split("/") if p and p != "."]
        if Path(rel).is_absolute() or Path(rel).drive or rel[:1] in ("/", "\\") or ".." in parts:
            raise ValueError(f"Not a folder inside {root.name}: {rel}")
        out.append(str(root.joinpath(*parts)))
    return out


def unwatch(registry, folders: list[str]) -> None:
    """Leave these folders out of the watch on the folder holding them, and end any watch inside."""
    folder_choices.change(unwatch=folders)
    _end_watches(registry, folders)


def _end_watches(registry, folders: list[str]) -> None:
    for lib in registry.list():
        if lib.watched and any(_relative(f, str(lib.root)) == "" for f in folders):
            registry.set_watched(lib.id, False)


def choose_now(registry, *, ignore: list[str], duplicates_only: list[str], restore: list[str]) -> None:
    """Save a choice while a job works in the folder: scans, the watcher and moves follow it from here
    on. What the indexes hold is put right by `settle`, once that job is done: it may still save
    what it found there. Remembered on disk, for when MediaMind is closed before."""
    with _pending_lock:
        _write_pending([*pending(), *ignore, *duplicates_only, *restore])
    folder_choices.change(ignore=ignore, duplicates_only=duplicates_only, restore=restore)
    _end_watches(registry, ignore)


def pending() -> list[str]:
    """Folders whose records don't follow their choice yet."""
    try:
        return json.loads((app_data_dir() / PENDING).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []


def _write_pending(folders: list[str]) -> None:
    file = app_data_dir() / PENDING
    if not folders:
        file.unlink(missing_ok=True)
        return
    file.parent.mkdir(parents=True, exist_ok=True)
    tmp = file.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(list(dict.fromkeys(folders)), indent=2), encoding="utf-8")
    replace_file(tmp, file)


def settle(registry) -> dict:
    """Make the indexes follow the choices saved by `choose_now`, as they are now: the last one
    counts, however often a folder was changed meanwhile."""
    folders = pending()
    by_choice: dict[str, list[str]] = {"ignore": [], "duplicates_only": [], "full": []}
    for f in folders:
        by_choice["ignore" if folder_choices.ignored_at(f) else "duplicates_only" if folder_choices.duplicates_only_at(f)
                  else "full"].append(f)
    known = [*by_choice["duplicates_only"], *by_choice["full"]]
    back = _bring_back(registry, known) if known else 0
    faces = take_faces_out(registry, by_choice["duplicates_only"]) if by_choice["duplicates_only"] else 0
    out = take_out(registry, by_choice["ignore"]) if by_choice["ignore"] else 0
    with _pending_lock:
        _write_pending([f for f in pending() if f not in folders])
    logger.info("folder choices settled for %d folder(s): %d files out of the index, faces of %d out, %d files known again",
                len(folders), out, faces, back)
    return {"removed": out, "returned": back, "faces_removed": faces}


def ignore(registry, folders: list[str]) -> int:
    """Returns how many files left the index."""
    started = time.monotonic()
    # First, so nothing takes a file in again meanwhile.
    folder_choices.change(ignore=folders)
    _end_watches(registry, folders)
    parked = take_out(registry, folders)
    logger.info("ignored %d folder(s): %d files out of the index in %.1f s", len(folders), parked, time.monotonic() - started)
    return parked


def duplicates_only(registry, folders: list[str]) -> tuple[int, int]:
    """Keep these folders for duplicates only. Returns (files known again, for those that were
    ignored; files whose faces left the index)."""
    started = time.monotonic()
    ignored = {folder_choices.key(p) for p in folders if folder_choices.ignored_at(p) is not None}
    folder_choices.change(duplicates_only=folders)
    back = _bring_back(registry, [p for p in folders if folder_choices.key(p) in ignored]) if ignored else 0
    out = take_faces_out(registry, folders)
    logger.info("%d folder(s) kept for duplicates only: faces of %d files out of the index, %d files known again, in %.1f s",
                len(folders), out, back, time.monotonic() - started)
    return back, out


def take_faces_out(registry, folders: list[str]) -> int:
    """Take the faces and people the indexes hold of these folders aside."""
    return _park(registry, folders, parked_files.park_faces)


def take_out(registry, folders: list[str]) -> int:
    """Take what the indexes hold of these ignored folders aside."""
    fingerprints.flush()
    parked = _park(registry, folders, parked_files.park)
    with closing(gp_store.open_global_db()) as gp:
        for folder in folders:
            parked_files.forget_shared(gp, folder)
    return parked


def _park(registry, folders: list[str], park) -> int:
    parked = 0
    touched = []
    for folder in folders:
        for lib in holding(registry, folder):
            try:
                if not library_index_exists(lib.root):
                    continue
                with closing(open_library_db(lib.root)) as conn:
                    parked += park(conn, lib.root, lib.id, _relative(folder, str(lib.root)) or "")
                    with closing(gp_store.open_global_db()) as gp:
                        unknown_faces.prune(gp, lib.id, conn)
                        gp.commit()
                touched.append(lib.id)
            except (LibraryOffline, OSError, sqlite3.Error):
                logger.exception("setting a folder aside: the index of %s could not be changed", lib.name)
                raise
    _refresh(registry, touched)
    return parked


def faces_found_before(registry, paths: list[str]) -> None:
    """Files that left a folder kept for duplicates only: the faces an earlier scan found in them
    count again. One nobody looked at yet waits for the next scan, like any new file."""
    from mediamind.core.ingest import ingest_path  # imports the scanner

    for path in paths:
        for lib in holding(registry, path):
            rel = _relative(path, str(lib.root))
            if not rel or not library_index_exists(lib.root):
                continue
            with closing(open_library_db(lib.root)) as conn:
                looked = [r[0] for r in conn.execute(
                    "SELECT DISTINCT e.provider_id FROM embeddings e JOIN files fi ON fi.content_hash = e.content_hash"
                    " WHERE fi.path = ?", (rel,))]
                for provider_id in looked:
                    ingest_path(conn, lib.root, lib.root / rel, provider=None, provider_id=provider_id, warm_thumbnail=False)


def restore(registry, folders: list[str]) -> int:
    """Everything counts again in these folders. Returns how many files are known again; faces come
    back with the next scan of the folder, which the caller starts."""
    started = time.monotonic()
    folder_choices.change(restore=folders)
    back = _bring_back(registry, folders)
    logger.info("%d folder(s) count in full again: %d files known again in %.1f s", len(folders), back, time.monotonic() - started)
    return back


def _bring_back(registry, folders: list[str]) -> int:
    still, no_faces = folder_choices.ignored_test(), folder_choices.no_faces_test()
    back = 0
    # A file lies in every registered folder around it: noted once, for the innermost.
    notes: dict[str, tuple] = {}
    inside = tuple(folder_choices.key(folder).rstrip("\\/") + os.sep for folder in folders)
    libs = {lib.id: lib for folder in folders for lib in holding(registry, folder)}.values()
    for lib in sorted(libs, key=lambda lib: len(lib.root.parts)):
        with closing(open_library_db(lib.root)) as conn:
            back += parked_files.unpark(conn, lib.root, lib.id, still, no_faces)
            known = conn.execute("SELECT path, content_hash, size, phash FROM files WHERE content_hash IS NOT NULL").fetchall()
        root = str(lib.root).rstrip("\\/")
        for r in known:
            full = os.path.join(root, os.path.normpath(r["path"]))
            at = os.path.normcase(full)
            if at.startswith(inside):
                notes[at] = (str(lib.root), full, r["content_hash"], r["size"], r["phash"] or None)
    fingerprints.note_all(list(notes.values()))
    return back


def _refresh(registry, library_ids: list[str]) -> None:
    from mediamind.core import example_cache, placement  # both import modules that import the scanner

    if library_ids:
        example_cache.refresh(registry, sorted(set(library_ids)))
    placement.forget_named_files()
