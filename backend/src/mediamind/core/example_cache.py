"""Global cache of named examples (docs/WATCHDOG_PLAN.md D5).

`teach.apply_in_registry` reads every library's database to gather the faces the user named,
which on a big setup (many libraries, offline vault folders) made each watched-folder batch slow.
This keeps those examples (name, embedding, library) in global_people.sqlite3 instead, so an
arrival batch reads one table.

With the one index there is nothing to copy: the same examples are one query away (`_app_examples`),
so the table is neither filled nor read. The rest of this module serves the folder indexes.

The cache is refreshed per library by `Refresher`, which the app marks after anything that can
change examples: any successful write request on a library, any finished job, and writes to the
cross-library people routes (which mark every library). Refreshing reads the off-drive index
only, so an offline library is refreshed from what it last knew and never probed.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from collections import defaultdict
from contextlib import closing
from typing import Callable

import numpy as np

from mediamind.config import app_data_dir
from mediamind.core import marks
from mediamind.core.faces import teach
from mediamind.store import fingerprints
from mediamind.store import global_people as gp_store
from mediamind.store import pool_writes, unified_views
from mediamind.store.db import reads_unified, when_free
from mediamind.store.unified_overview import app_wide, folders_holding

logger = logging.getLogger(__name__)


# One at a time: of two side by side, the one that read before a name was given could save last.
_one_refresh = threading.Lock()


def refresh_library(gp: sqlite3.Connection, library_id: str, conn: sqlite3.Connection) -> int:
    """Replace this library's cached examples with what its database says now. Saves `gp`."""
    if reads_unified():
        return 0
    gp.commit()  # never wait for the other one with the store locked
    with _one_refresh:
        return _refresh_library(gp, library_id, conn)


def _refresh_library(gp: sqlite3.Connection, library_id: str, conn: sqlite3.Connection) -> int:
    rows = []
    providers = [r["provider_id"] for r in conn.execute(
        "SELECT DISTINCT provider_id FROM face_assignments WHERE source = 'user'")]
    for provider_id in providers:
        for e in teach.library_examples(conn, provider_id):
            if e.name and e.learn:
                rows.append((library_id, provider_id, teach.name_key(e.name), " ".join(e.name.split()),
                             np.asarray(e.embedding, dtype=np.float32).tobytes()))
    pool_writes.replace_example_cache(gp, library_id, rows)
    gp.commit()
    return len(rows)


_memo_lock = threading.Lock()
_memo: dict[tuple, tuple[int, list]] = {}  # (data dir, provider) -> (index version, examples)
_refreshing: set[tuple] = set()


def _app_examples(provider_id: str | None = None, fresh: bool = True):
    """Every named example in the one index, each face once:
    (ids of the folders holding its file, provider, name, embedding).

    Kept until the index changes: matching them up costs a few hundred ms in a large library, and
    Who's who asks for them on every click of a face (the names to pick from, the closest people).
    `unified_views.index_version` moves with every commit, from this process or any other, so a
    kept answer with `fresh` is never older than the index. Without `fresh` (a hint on screen, as
    the closest people are) the kept answer is used even after a change and is read again in the
    background, so a click right after naming someone does not wait for it (2026-12-14: naming
    faces one after another took seconds a click). Sorting always asks with `fresh`.
    """
    key = (str(app_data_dir()), provider_id)
    version = _moment()
    with _memo_lock:
        kept = _memo.get(key)
        reading = _reading.setdefault(key, threading.Lock())
    if kept is not None and kept[0] == version:
        return iter(kept[1])
    if kept is not None and not fresh:
        _refresh_aside(key, provider_id)
        return iter(kept[1])
    with reading:  # one thread reads them, the others take its answer
        with _memo_lock:
            newer = _memo.get(key)
        if newer is not None and newer is not kept and newer[0] >= version:
            return iter(newer[1])
        version = _moment()
        examples = list(_read_app_examples(provider_id))
        with _memo_lock:
            _memo[key] = (version, examples)
    return iter(examples)


_reading: dict[tuple, threading.Lock] = {}
_only_shown = False


def only_shown() -> None:
    """For a process that never sorts or files (api/pages.py): the examples are read again when someone
    is named or files were sorted in, not at every commit of a file being read."""
    global _only_shown
    _only_shown = True


def _moment():
    return (marks.at(marks.WRITTEN), marks.at(marks.ARRIVED)) if _only_shown else unified_views.index_version()


def _refresh_aside(key: tuple, provider_id: str | None) -> None:
    with _memo_lock:
        if key in _refreshing:
            return
        _refreshing.add(key)

    def run() -> None:
        try:
            version = _moment()
            examples = list(_read_app_examples(provider_id))
            with _memo_lock:
                _memo[key] = (version, examples)
        except Exception:
            logger.exception("named examples: reading them again in the background failed")
        finally:
            with _memo_lock:
                _refreshing.discard(key)

    threading.Thread(target=run, name="named-examples", daemon=True).start()


def _read_app_examples(provider_id: str | None):
    with closing(app_wide()) as conn:
        conn.execute("BEGIN")  # one moment of the index: a file moved between two reads failed an arrivals job
        holding = folders_holding(conn)
        providers = [provider_id] if provider_id else [r["provider_id"] for r in conn.execute(
            "SELECT DISTINCT provider_id FROM face_assignments WHERE source = 'user'")]
        for provider in providers:
            examples = teach.library_examples(conn, provider)
            where = {r["id"]: (r["volume_id"], r["path_key"]) for r in conn.execute(
                "SELECT f.id, fi.volume_id, fi.path_key FROM faces f JOIN files fi ON fi.id = f.file_id"
                " WHERE f.id IN (SELECT value FROM json_each(?))", (json.dumps([e.face_id for e in examples]),))}
            for e in examples:
                # Not in `where`: the face was removed between the two reads.
                if not e.name or not e.learn or e.face_id not in where:
                    continue
                yield holding(*where[e.face_id]), provider, " ".join(e.name.split()), e.embedding


def examples_of(key: str) -> list[tuple[str, dict]]:
    """The named examples of the person called `key` (a `teach.name_key`), from the one index in one
    pass: (id of a folder holding the face's file, the face row with its path inside that folder).
    A face in nested folders comes once for each, as asking each folder in turn gave it."""
    with closing(app_wide()) as conn:
        conn.execute("BEGIN")
        persons = [(r["id"], r["provider_id"]) for r in conn.execute(
            "SELECT id, name, provider_id FROM persons WHERE name IS NOT NULL") if teach.name_key(r["name"]) == key]
        if not persons:
            return []
        folders = {r["id"]: r["path"] for r in conn.execute("SELECT id, path FROM folders")}
        holding = folders_holding(conn)
        out: list[tuple[str, dict]] = []
        for provider in sorted({p for _, p in persons}):
            ids = [i for i, p in persons if p == provider]
            rows = conn.execute(
                f"""SELECT f.id, f.file_id, f.frame_no, f.bbox_x2 - f.bbox_x1 AS w, f.person_id, p.name,
                          fi.path, fi.volume_id, fi.path_key, fi.kind, f.embedding,
                          f.bbox_x1, f.bbox_y1, f.bbox_x2, f.bbox_y2, fi.content_hash
                   FROM faces f JOIN files fi ON fi.id = f.file_id JOIN persons p ON p.id = f.person_id
                   WHERE f.provider_id = ? AND f.person_id IN ({",".join("?" * len(ids))})""",
                (provider, *ids)).fetchall()
            examples = {e.face_id for e in teach.library_examples(conn, provider, rows)}
            for r in rows:
                if r["id"] not in examples:
                    continue
                for folder in holding(r["volume_id"], r["path_key"]):
                    base = folders[folder]
                    out.append((folder, {**dict(r), "path": r["path"][len(base) + 1:] if base else r["path"]}))
        return out


def rows(gp: sqlite3.Connection, provider_id: str | None = None, fresh: bool = True):
    """(library_id, provider_id, name_key, name) for every named example and folder holding it.
    `fresh`: see `_app_examples`."""
    if reads_unified():
        for folders, provider, name, _ in _app_examples(provider_id, fresh):
            for library_id in folders:
                yield library_id, provider, teach.name_key(name), name
        return
    for r in gp.execute("SELECT library_id, provider_id, name_key, name FROM example_cache"):
        if provider_id is None or r["provider_id"] == provider_id:
            yield r["library_id"], r["provider_id"], r["name_key"], r["name"]


def name_sums(gp: sqlite3.Connection) -> dict[tuple[str, str], np.ndarray]:
    """(provider_id, name key) -> the sum of that name's example faces. A name given in Who's who
    has these and no stored centre."""
    sums: dict[tuple[str, str], np.ndarray] = {}
    if reads_unified():
        found = ((provider, teach.name_key(name), e) for _, provider, name, e in _app_examples())
    else:
        found = ((r["provider_id"], r["name_key"], np.frombuffer(r["embedding"], dtype=np.float32))
                 for r in gp.execute("SELECT provider_id, name_key, embedding FROM example_cache"))
    for provider, key, embedding in found:
        sums[provider, key] = sums.get((provider, key), 0) + embedding
    return sums


def foreign_examples(gp: sqlite3.Connection, provider_id: str, exclude_library: str,
                     library_ids: set[str], fresh: bool = True) -> tuple[dict[str, list[np.ndarray]], dict[str, str]]:
    """Named examples of every other registered library, in `teach.pool_foreign_examples`' shape.
    `fresh`: see `_app_examples`."""
    pooled: dict[str, list[np.ndarray]] = defaultdict(list)
    display: dict[str, str] = {}
    if reads_unified():
        for folders, _, name, embedding in _app_examples(provider_id, fresh):
            # Once per other folder holding the file, as the per-folder copies counted it: matching
            # weighs repeats, so counting once would change who faces are sorted to.
            for _ in library_ids.intersection(folders) - {exclude_library}:
                key = teach.name_key(name)
                pooled[key].append(embedding)
                display.setdefault(key, name)
        return dict(pooled), display
    for r in gp.execute("SELECT library_id, name_key, name, embedding FROM example_cache"
                        " WHERE provider_id = ? AND library_id != ?", (provider_id, exclude_library)):
        if r["library_id"] not in library_ids:
            continue
        pooled[r["name_key"]].append(np.frombuffer(r["embedding"], dtype=np.float32))
        display.setdefault(r["name_key"], r["name"])
    return dict(pooled), display


def _open_index(lib):
    """The library's off-drive index, or None when it has none (never touches the drive)."""
    from mediamind.store.db import library_index_exists, open_library_db

    return open_library_db(lib.root) if library_index_exists(lib.root) else None


def refresh(registry, library_ids: list[str] | None = None) -> None:
    """Refresh the given libraries (all registered ones when None)."""
    if reads_unified():
        return
    libs = registry.list() if library_ids is None else [l for l in map(registry.get, library_ids) if l]
    gp = gp_store.open_global_db()
    try:
        for lib in libs:
            try:
                conn = _open_index(lib)
                if conn is None:
                    continue
                try:
                    when_free(gp, lambda: refresh_library(gp, lib.id, conn))
                finally:
                    conn.close()
            except sqlite3.Error:
                logger.warning("example cache: refresh of %s failed", lib.name, exc_info=True)
    finally:
        gp.close()


class Refresher:
    """One background thread that refreshes marked libraries and flushes buffered fingerprints,
    so neither ever runs on a request or on the event loop."""

    _DEBOUNCE_S = 0.5

    def __init__(self, registry, on_startup: Callable[[], None] | None = None) -> None:
        self._registry = registry
        self._pending: set[str] = set()
        self._all = False
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._on_startup = on_startup
        self._stopped = False
        self._busy = False
        self.ready = threading.Event()  # set once the startup backfill has finished (or failed)
        self._thread = threading.Thread(target=self._run, name="example-cache", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Finish the refresh under way and end the thread (app shutdown)."""
        self._stopped = True
        self._wake.set()
        self._thread.join(timeout=10)

    def mark(self, library_id: str | None = None) -> None:
        """Refresh this library soon (every library when None)."""
        with self._lock:
            if library_id is None:
                self._all = True
            else:
                self._pending.add(library_id)
        self._wake.set()

    def current(self) -> bool:
        """Whether the cache holds every change marked so far."""
        with self._lock:
            return self.ready.is_set() and not (self._pending or self._all or self._busy)

    def mark_path(self, path: str) -> None:
        """A successful write request: its library, or every library for the cross-library routes."""
        parts = path.strip("/").split("/")
        if len(parts) >= 3 and parts[:2] == ["v1", "libraries"] and parts[2] != "watch":
            self.mark(parts[2])
        elif len(parts) >= 2 and parts[:2] in (["v1", "global"], ["v1", "people-view"]):
            self.mark()

    def _run(self) -> None:
        if self._on_startup is not None and not self._stopped:
            try:
                self._on_startup()
            except Exception:
                logger.exception("example cache: startup backfill failed")
        self.ready.set()
        while not self._stopped:
            self._wake.wait()
            self._wake.clear()
            if self._stopped:
                return
            time.sleep(self._DEBOUNCE_S)
            with self._lock:
                ids, everything = list(self._pending), self._all
                self._pending.clear()
                self._all = False
                self._busy = True
            fingerprints.flush()
            try:
                refresh(self._registry, None if everything else ids)
            except Exception:
                logger.exception("example cache: refresh failed")
            with self._lock:
                self._busy = False
