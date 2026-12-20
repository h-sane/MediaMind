"""Copies of one folder's files that live in other folders, and what is there to be seen right now.

A watched folder's new files are compared with every folder as they arrive (core/arrivals.py), but
a pair can also come about any other way: a scan of a folder that was already full, a move, a copy
that landed on the other side later. `record_folder` finds those from the index alone (no drive is
read for the comparison), after every duplicate check, after every finished job that moved files,
and once at start for the watched folders. Pairs are kept in `arrival_copies`, one row a pair.

`pairs` is what the Duplicates page and Suggestions show: the open pairs with one side in the
folder. A file that is gone ends its pair; one on a drive that is away stays, marked "offline".
"""

from __future__ import annotations

import logging
import os
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from mediamind.core import folder_role
from mediamind.core.concurrency import run_with_timeout
from mediamind.core.reachability import mark_reachable, reachable_now
from mediamind.core.safety import recycle_bin_supported
from mediamind.core.scanner import kind_of
from mediamind.store import fingerprints
from mediamind.store import global_people as gp_store
from mediamind.store.db import LibraryOffline, open_library_db
from mediamind.store.file_lookup import file_rows_for

logger = logging.getLogger(__name__)

OK, OFFLINE, GONE = "ok", "offline", "gone"
LISTING_SECONDS = 30.0  # a folder whose own date did not change is listed again after this anyway


def under(path: str, folder: str) -> bool:
    """`path` is below `folder`, by name only: both come from the index, written the same way."""
    return os.path.normcase(path).startswith(os.path.normcase(folder).rstrip("\\/") + os.sep)


def relative(path: str, folder: str) -> str:
    return path[len(folder.rstrip("\\/")) + 1:].replace("\\", "/")


PAGE_WAIT_SECONDS = 1.0  # what one read of a page may wait for drives, all its folders together
JOB_WAIT_SECONDS = 120.0

UNKNOWN = object()  # a folder never listed yet, its drive still reading

_listings: dict[str, tuple[float, int, frozenset[str], float]] = {}  # folder -> when, its date, names, seconds it took
_readers: dict[str, ThreadPoolExecutor] = {}
_reading: dict[str, Future] = {}
_listings_lock = threading.Lock()


def _names_in(folder: str) -> frozenset[str] | None:
    """File names in `folder` (lower case), read again when the folder's date changed, and now and
    then anyway. Empty when the folder is gone, None when it can't be read."""
    try:
        stamp = os.stat(folder).st_mtime_ns
        with _listings_lock:
            hit = _listings.get(folder)
        # A vault can take half a minute over a folder of thousands: at most a twentieth of the time.
        if hit is not None and hit[1] == stamp and time.monotonic() - hit[0] < max(LISTING_SECONDS, 20 * hit[3]):
            return hit[2]
        started = time.monotonic()
        names = frozenset(e.name.casefold() for e in os.scandir(folder))
        took = time.monotonic() - started
    except FileNotFoundError:
        return frozenset()
    except OSError:
        return None
    with _listings_lock:
        if len(_listings) > 2000:
            _listings.clear()
        _listings[folder] = (time.monotonic(), stamp, names, took)
    return names


def _listing(root: str, folder: str, wait: float):
    """_names_in, waited for at most `wait` seconds: past that what it said last time, or UNKNOWN,
    while the read goes on for the next question. Two reads at a time for each drive, so one that
    hangs holds nothing else up."""
    with _listings_lock:
        future = _reading.get(folder)
        if future is None:
            pool = _readers.get(root) or _readers.setdefault(root, ThreadPoolExecutor(2, thread_name_prefix="listing"))
            future = _reading[folder] = pool.submit(_names_in, folder)
            future.add_done_callback(lambda _: _reading.pop(folder, None))
    try:
        return future.result(timeout=max(0.0, wait))
    except FutureTimeout:
        with _listings_lock:
            hit = _listings.get(folder)
        return UNKNOWN if hit is None else hit[2]


class Presence:
    """Whether files are there to be seen, for one read of a page: each drive asked once. `patient`
    for a job, which waits for a slow drive; a page shows a file it can't tell about yet, and the
    next read knows."""

    def __init__(self, libraries, patient: bool = False) -> None:
        self._roots = sorted((str(lib.root) for lib in libraries), key=len)
        self._up: dict[str, bool] = {}
        self._asked: set[str] = set()
        self._names: dict[str, object] = {}
        self._patient = patient
        self._left = PAGE_WAIT_SECONDS

    def root_of(self, path: str) -> str:
        """The outermost scanned folder holding `path` (a folder inside it may have been deleted,
        which is not the same as its drive being away), else the file's own folder."""
        return next((r for r in self._roots if under(path, r)), os.path.dirname(path))

    def state(self, path: str) -> str:
        root = self.root_of(path)
        if root not in self._up:
            self._up[root] = reachable_now(Path(root))
        if not self._up[root]:
            return OFFLINE
        folder = os.path.dirname(path)
        if folder not in self._names:
            started = time.monotonic()
            self._names[folder] = _listing(root, folder, JOB_WAIT_SECONDS if self._patient else self._left)
            self._left -= time.monotonic() - started
        names = self._names[folder]
        if names is None:
            return OFFLINE
        if names is UNKNOWN:
            return OFFLINE if self._patient else OK
        if os.path.basename(path).casefold() in names:
            return OK
        # Not there. That the drive is up may be an answer of seconds ago, and a drive just unplugged
        # must not read as files deleted: ask it again, once, before calling anything gone.
        if root not in self._asked:
            self._asked.add(root)
            self._up[root] = run_with_timeout(lambda: os.path.isdir(root), 5.0) is True
            if self._up[root]:
                mark_reachable(Path(root))
        return GONE if self._up[root] else OFFLINE


@dataclass(frozen=True)
class Side:
    path: str  # absolute
    state: str
    size: int
    mtime: float
    kind: str
    width: int
    height: int
    inside: bool  # in the folder asked about
    recycle_bin: bool


@dataclass(frozen=True)
class Pair:
    id: int  # arrival_copies
    match: str  # "exact" | "near"
    new: Side  # the side recorded as the new one ("new" / "there" in api/routes/inbox.py)
    there: Side
    keep_new: bool
    other_folder: str  # the folder outside, as the user knows it


@lru_cache(maxsize=256)
def _bin_at(root: str) -> bool:
    return recycle_bin_supported(Path(root))


def _facts(libraries, paths: list[str]) -> dict[str, dict]:
    """Size, date and pixels of these files from the index, so a file on a drive that is away still
    has them. Keyed by path as given."""
    by_root: dict[str, list[str]] = {}
    innermost = sorted((str(lib.root) for lib in libraries), key=len, reverse=True)
    for p in dict.fromkeys(paths):
        if (root := next((r for r in innermost if under(p, r)), None)) is not None:
            by_root.setdefault(root, []).append(p)
    out: dict[str, dict] = {}
    for root, mine in by_root.items():
        try:
            conn = open_library_db(Path(root))
        except (LibraryOffline, OSError):
            continue
        try:
            names = {relative(p, root).casefold(): p for p in mine}
            rels = [relative(p, root) for p in mine]
            for i in range(0, len(rels), 400):
                for r in file_rows_for(conn, rels[i:i + 400], "path, size, mtime, kind, width, height"):
                    if (p := names.get(r["path"].casefold())) is not None:
                        out[p] = dict(r)
        finally:
            conn.close()
    return out


def pairs(registry, root: str, presence: Presence | None = None) -> list[Pair]:
    """The open pairs with exactly one side below `root` (both sides below it are the folder's own
    sets), newest first."""
    from mediamind.core.arrivals import other_folder

    libraries = registry.list()
    presence = presence or Presence(libraries)
    gp = gp_store.open_global_db()
    try:
        rows = [dict(r) for r in gp.execute(
            "SELECT * FROM arrival_copies WHERE resolved IS NULL AND size != 0 ORDER BY at DESC, id DESC")]
    finally:
        gp.close()
    seen, live = set(), []
    for r in rows:
        key = frozenset((os.path.normcase(r["path"]), os.path.normcase(r["other_path"])))
        if len(key) < 2 or key in seen or under(r["path"], root) == under(r["other_path"], root):
            continue
        r["states"] = presence.state(r["path"]), presence.state(r["other_path"])
        if GONE in r["states"]:
            continue
        seen.add(key)
        live.append(r)
    facts = _facts(libraries, [p for r in live for p in (r["path"], r["other_path"])])

    def side(path: str, state: str, size: int) -> Side:
        f = facts.get(path, {})
        return Side(path, state, f.get("size") or size, f.get("mtime") or 0.0, f.get("kind") or kind_of(Path(path)),
                    f.get("width") or 0, f.get("height") or 0, under(path, root),
                    state == OK and _bin_at(presence.root_of(path)))

    out = []
    for r in live:
        new, there = side(r["path"], r["states"][0], r["size"] or 0), side(r["other_path"], r["states"][1], r["size"] or 0)
        outside = there if new.inside else new
        lib_id = r["other_library_id"] if outside is there else r["library_id"]
        out.append(Pair(r["id"], "exact" if r["kind"] == "exact" else "near", new, there,
                        _keep_new(registry, r, new, there), other_folder(registry, outside.path, lib_id)))
    return out


def _keep_new(registry, row: dict, new: Side, there: Side) -> bool:
    """Which side is suggested to stay: the better picture, then the one already sorted into a
    folder rather than the one still in an inbox, then the one that was there first."""
    quality = lambda s: (s.width * s.height, s.size)
    if row["kind"] != "exact" and quality(new) != quality(there):
        return quality(new) > quality(there)
    in_inbox = lambda lib_id: bool(lib_id) and folder_role.is_inbox(registry, lib_id)
    return in_inbox(row["other_library_id"]) and not in_inbox(row["library_id"])


def record_folder(registry, library_id: str) -> int:
    """Find and keep every pair between this folder's files and other folders', from the index.
    Pairs the user said to keep are not asked about again. Returns how many are new."""
    from mediamind.core.arrivals import record_copies

    lib = registry.get(library_id)
    if lib is None:
        return 0
    started = time.monotonic()
    fingerprints.flush()
    conn = open_library_db(lib.root)
    try:
        # Every file of the folder is in the batch, and find_copies never pairs two of a batch:
        # what it finds is outside the folder.
        arrivals = [fingerprints.Arrival(str(lib.root / r["path"]), r["content_hash"], r["size"] or 0, r["phash"], library_id)
                    for r in conn.execute("SELECT path, content_hash, size, phash FROM files WHERE content_hash IS NOT NULL")]
    finally:
        conn.close()
    gp = gp_store.open_global_db()
    try:
        exists = still_there(registry)
        found = fingerprints.find_copies(gp, arrivals, exists)
        gp.commit()
        # ponytail: one counterpart a file; a file kept beside its first copy is not asked about a
        # second one until that changes.
        answered = {frozenset((os.path.normcase(r["path"]), os.path.normcase(r["other_path"]))) for r in gp.execute(
            "SELECT path, other_path FROM arrival_copies WHERE resolved = 'kept'")}
        waiting = {frozenset((os.path.normcase(r["path"]), os.path.normcase(r["other_path"]))) for r in gp.execute(
            "SELECT path, other_path FROM arrival_copies WHERE resolved IS NULL")}
        fresh = []
        for c in found:
            key = frozenset((os.path.normcase(c.arrival.path), os.path.normcase(c.other_path)))
            if key not in answered and key not in waiting:
                waiting.add(key)
                fresh.append(c)
        new = sum(c["added"] for c in record_copies(gp, registry, library_id, fresh))
    finally:
        gp.close()
    logger.info("Copies in other folders: %d files of %s compared in %.1f s, %d have one, %d new",
                len(arrivals), lib.name, time.monotonic() - started, len(found), new)
    return new


def still_there(registry):
    """exists(path, library_id) for fingerprints.find_copies. A drive that is away is answered from
    the index, which drops a file once it is seen to be gone; the fingerprints alone do not."""
    presence = Presence(registry.list(), patient=True)
    indexed: dict[str, set[str]] = {}

    def in_index(path: str, library_id: str | None) -> bool:
        lib = registry.get(library_id) if library_id else None
        if lib is None or not under(path, str(lib.root)):
            return False
        if library_id not in indexed:
            try:
                conn = open_library_db(lib.root)
            except (LibraryOffline, OSError):
                return False
            try:
                indexed[library_id] = {r["path"].casefold() for r in conn.execute("SELECT path FROM files")}
            finally:
                conn.close()
        return relative(path, str(lib.root)).casefold() in indexed[library_id]

    def exists(path: str, library_id: str | None) -> bool | None:
        state = presence.state(path)
        if state == OFFLINE:
            # Never False: a drive that can't be read is no reason to forget a fingerprint.
            return None if in_index(path, library_id) else fingerprints.SKIP
        return state == OK

    return exists


class Recheck:
    """Runs `record_folder` in the background, one folder at a time, each asked-for folder once."""

    def __init__(self, registry, done=lambda: None) -> None:
        self._registry, self._done = registry, done
        self._wanted: set[str] = set()
        self._lock = threading.Lock()
        self._running = False

    def ask(self, library_ids) -> None:
        with self._lock:
            self._wanted.update(library_ids)
            if self._running or not self._wanted:
                return
            self._running = True
        threading.Thread(target=self._run, name="copies-recheck", daemon=True).start()

    def _run(self) -> None:
        while True:
            with self._lock:
                if not self._wanted:
                    self._running = False
                    return
                library_id = self._wanted.pop()
            try:
                if record_folder(self._registry, library_id):
                    self._done()
            except Exception:
                logger.exception("Copies in other folders: %s could not be compared", library_id)
