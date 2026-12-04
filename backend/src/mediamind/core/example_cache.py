"""Global cache of named examples (docs/WATCHDOG_PLAN.md D5).

`teach.apply_in_registry` reads every library's database to gather the faces the user named,
which on a big setup (many libraries, offline vault folders) made each watched-folder batch slow.
This keeps those examples (name, embedding, library) in global_people.sqlite3 instead, so an
arrival batch reads one table.

The cache is refreshed per library by `Refresher`, which the app marks after anything that can
change examples: any successful write request on a library, any finished job, and writes to the
cross-library people routes (which mark every library). Refreshing reads the off-drive index
only, so an offline library is refreshed from what it last knew and never probed.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections import defaultdict
from typing import Callable

import numpy as np

from mediamind.core.faces import teach
from mediamind.store import fingerprints
from mediamind.store import global_people as gp_store

logger = logging.getLogger(__name__)


def refresh_library(gp: sqlite3.Connection, library_id: str, conn: sqlite3.Connection) -> int:
    """Replace this library's cached examples with what its database says now."""
    rows = []
    providers = [r["provider_id"] for r in conn.execute(
        "SELECT DISTINCT provider_id FROM face_assignments WHERE source = 'user'")]
    for provider_id in providers:
        for e in teach.library_examples(conn, provider_id):
            if e.name:
                rows.append((library_id, provider_id, teach.name_key(e.name), " ".join(e.name.split()),
                             np.asarray(e.embedding, dtype=np.float32).tobytes()))
    gp.execute("DELETE FROM example_cache WHERE library_id = ?", (library_id,))
    gp.executemany("INSERT INTO example_cache (library_id, provider_id, name_key, name, embedding)"
                   " VALUES (?, ?, ?, ?, ?)", rows)
    gp.commit()
    return len(rows)


def foreign_examples(gp: sqlite3.Connection, provider_id: str, exclude_library: str,
                     library_ids: set[str]) -> tuple[dict[str, list[np.ndarray]], dict[str, str]]:
    """Named examples of every other registered library, in `teach.pool_foreign_examples`' shape."""
    pooled: dict[str, list[np.ndarray]] = defaultdict(list)
    display: dict[str, str] = {}
    for r in gp.execute("SELECT library_id, name_key, name, embedding FROM example_cache"
                        " WHERE provider_id = ? AND library_id != ?", (provider_id, exclude_library)):
        if r["library_id"] not in library_ids:
            continue
        pooled[r["name_key"]].append(np.frombuffer(r["embedding"], dtype=np.float32))
        display.setdefault(r["name_key"], r["name"])
    return dict(pooled), display


def _open_index(lib):
    """The library's off-drive index, or None when it has none (never touches the drive)."""
    from mediamind.config import library_index_db_path
    from mediamind.store.db import open_db

    db = library_index_db_path(lib.root)
    return open_db(db) if db.exists() else None


def refresh(registry, library_ids: list[str] | None = None) -> None:
    """Refresh the given libraries (all registered ones when None)."""
    libs = registry.list() if library_ids is None else [l for l in map(registry.get, library_ids) if l]
    gp = gp_store.open_global_db()
    try:
        for lib in libs:
            try:
                conn = _open_index(lib)
                if conn is None:
                    continue
                try:
                    refresh_library(gp, lib.id, conn)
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
            fingerprints.flush()
            try:
                refresh(self._registry, None if everything else ids)
            except Exception:
                logger.exception("example cache: refresh failed")
