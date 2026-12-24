"""Copies of one folder's files that live in other folders, and what is there to be seen right now.

A watched folder's new files are compared with every folder as they arrive (core/arrivals.py), but
a pair can also come about any other way: a scan of a folder that was already full, a move, a copy
that landed on the other side later. `record_folder` finds those from the index alone (no drive is
read for the comparison), after every duplicate check, after every finished job that moved files,
and once at start for the watched folders. Pairs are kept in `arrival_copies`, one row a pair;
`core/copy_sets.py` puts every copy of a file into one set for the page.

`pairs` is what the Duplicates page and Suggestions show: the open pairs with one side in the
folder. A file that is gone ends its pair; one on a drive that is away stays, marked "offline".
"""

from __future__ import annotations

import contextlib
import logging
import os
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path

from mediamind.core import departed, folder_role, foreground
from mediamind.core.concurrency import TIMED_OUT, run_with_timeout
from mediamind.core.drives import picture_readers
from mediamind.core.reachability import mark_reachable, reachable_now
from mediamind.core.safety import recycle_bin_supported
from mediamind.core.scanner import KIND_IMAGE, KIND_VIDEO, kind_of
from mediamind.store import fingerprints, inbox_writes, video_prints
from mediamind.store import global_people as gp_store
from mediamind.store.db import LibraryOffline, open_library_db
from mediamind.store.file_lookup import file_id_for, file_rows_for
from mediamind.store.persons import set_picture_size

logger = logging.getLogger(__name__)

OK, OFFLINE, GONE = "ok", "offline", "gone"
# arrival_copies.kind -> how the Duplicates page groups it. "same": one video saved twice, so its
# header differs and nothing else.
MATCH = {"exact": "exact", "same": "exact", "lookalike": "near", "longer": "longer"}
LISTING_SECONDS = 30.0  # a folder whose own date did not change is listed again after this anyway


def under(path: str, folder: str) -> bool:
    """`path` is below `folder`, by name only: both come from the index, written the same way."""
    return os.path.normcase(path).startswith(_prefix(folder))


@lru_cache(maxsize=4096)
def _prefix(folder: str) -> str:
    return os.path.normcase(folder).rstrip("\\/") + os.sep


class Roots:
    """Which of some folders hold a file, found by walking up its own path: the time does not grow
    with the number of folders."""

    def __init__(self, folders) -> None:
        self._known = {_prefix(f): f for f in folders}

    def above(self, path: str) -> list[str]:
        """The folders `path` is below, the innermost first."""
        at, found = os.path.normcase(path), []
        end = at.rfind(os.sep)
        while end >= 0:
            if (f := self._known.get(at[:end + 1])) is not None:
                found.append(f)
            end = at.rfind(os.sep, 0, end)
        return found


def relative(path: str, folder: str) -> str:
    return path[len(folder.rstrip("\\/")) + 1:].replace("\\", "/")


PAGE_WAIT_SECONDS = 0.3  # what one read of a page may wait for drives, all its folders together
JOB_WAIT_SECONDS = 20.0  # what a job may wait for one drive, all its folders together
CLOSE_SECONDS = 30.0  # what one check may spend asking whether files of open pairs are still there
ASK_DEAD_SECONDS = 3600.0  # and how long a pair is left alone after that: a question a file, maybe on a vault
MEASURE_SECONDS = 20.0  # what one check may spend reading the sizes of pictures

UNKNOWN = object()  # a folder never listed yet, its drive still reading

_listings: dict[str, tuple[float, int, dict[str, int | None], float]] = {}  # folder -> when, its date, names, seconds it took
_readers: dict[str, ThreadPoolExecutor] = {}
_reading: dict[str, Future] = {}
_listings_lock = threading.Lock()


def stand_aside() -> bool:
    """Whether a job is moving or removing the user's files now: a page then shows what its folders
    held a moment ago and lists none (the app sets this). A vault serves one caller at a time: a
    move of 30 files waited 12 minutes for one new folder behind these listings (2026-12-20)."""
    return False


def _listed_size(entry: os.DirEntry) -> int | None:
    """Size of a listed file. Windows sends it with the listing; elsewhere it would be a question
    a file, so it is left out."""
    if os.name != "nt":
        return None
    try:
        return entry.stat(follow_symlinks=False).st_size
    except OSError:
        return None


def names_in(folder: str) -> dict[str, int | None] | None:
    """File names in `folder` (lower case) with their sizes where the listing says them, read again
    when the folder's date changed, and now and then anyway. Empty when the folder is gone, None
    when it can't be read."""
    try:
        stamp = os.stat(folder).st_mtime_ns
        with _listings_lock:
            hit = _listings.get(folder)
        # A vault can take half a minute over a folder of thousands: at most a twentieth of the time.
        if hit is not None and hit[1] == stamp and time.monotonic() - hit[0] < max(LISTING_SECONDS, 20 * hit[3]):
            return hit[2]
        started = time.monotonic()
        names = {e.name.casefold(): _listed_size(e) for e in os.scandir(folder)}
        took = time.monotonic() - started
    except FileNotFoundError:
        return {}
    except OSError:
        return None
    with _listings_lock:
        if len(_listings) > 2000:
            _listings.clear()
        _listings[folder] = (time.monotonic(), stamp, names, took)
    return names


def _listing_began(folder: str) -> float:
    """When the listing kept of `folder` was begun (time.time()), 0 without one."""
    with _listings_lock:
        hit = _listings.get(folder)
    return time.time() - (time.monotonic() - hit[0]) - hit[3] if hit is not None else 0.0


def forget_listings(paths) -> None:
    """Files deleted or moved by the app: their folders are listed again, also on a vault that does
    not move a folder's date."""
    with _listings_lock:
        for folder in {os.path.dirname(str(p)) for p in paths}:
            _listings.pop(folder, None)


def _listing(root: str, folder: str, wait: float):
    """names_in, waited for at most `wait` seconds: past that what it said last time, or UNKNOWN,
    while the read goes on for the next question. Two reads at a time for each drive, so one that
    hangs holds nothing else up."""
    if wait <= PAGE_WAIT_SECONDS and stand_aside():
        with _listings_lock:
            hit = _listings.get(folder)
        return UNKNOWN if hit is None else hit[2]
    with _listings_lock:
        future = _reading.get(folder)
        if future is None:
            pool = _readers.get(root) or _readers.setdefault(root, ThreadPoolExecutor(2, thread_name_prefix="listing"))
            future = _reading[folder] = pool.submit(names_in, folder)
            future.add_done_callback(lambda _: _reading.pop(folder, None))
        if wait <= PAGE_WAIT_SECONDS and folder in _listings:
            wait = min(wait, 0.05)  # a page shows what the folder held a moment ago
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
        self._roots = Roots(str(lib.root) for lib in libraries)
        self._root: dict[str, str] = {}  # folder -> root_of
        self._up: dict[str, bool] = {}
        self._asked: dict[str, bool | None] = {}
        self._names: dict[str, object] = {}
        self._began: dict[str, float] = {}  # folder -> when that listing was begun
        self._patient = patient
        self._left: dict[str, float] = {}

    def root_of(self, path: str) -> str:
        """The outermost scanned folder holding `path` (a folder inside it may have been deleted,
        which is not the same as its drive being away), else the file's own folder."""
        folder = os.path.dirname(path)
        if folder not in self._root:
            self._root[folder] = next(reversed(self._roots.above(path)), folder)
        return self._root[folder]

    def _still_up(self, root: str) -> bool | None:
        """Whether the drive answers this moment, asked once a read. None: too busy to say."""
        if root not in self._asked:
            outcome = run_with_timeout(lambda: os.path.isdir(root), 5.0)
            self._asked[root] = None if outcome is TIMED_OUT else bool(outcome)
            if outcome is True:
                mark_reachable(Path(root))
            elif outcome is False:
                self._up[root] = False
        return self._asked[root]

    def state(self, path: str) -> str:
        root = self.root_of(path)
        gone_at = departed.when(path)
        if root not in self._up:
            self._up[root] = reachable_now(Path(root))
        if not self._up[root]:
            return GONE if gone_at is not None else OFFLINE
        folder = os.path.dirname(path)
        if folder not in self._names:
            started = time.monotonic()
            # A job waits for each drive; past that the index answers for it, as for one that is away.
            drive, most = (root, JOB_WAIT_SECONDS) if self._patient else ("", PAGE_WAIT_SECONDS)
            left = self._left.get(drive, most)
            self._names[folder] = _listing(root, folder, left)
            self._left[drive] = left - (time.monotonic() - started)
            self._began[folder] = _listing_began(folder)
        names = self._names[folder]
        if gone_at is not None and self._began[folder] <= gone_at + 0.05:  # two clocks, 16 ms a tick
            return GONE  # it left after that folder was listed
        if names is None:  # this folder can't be read, which alone doesn't make its drive away
            return OK if not self._patient and self._still_up(root) is not False else OFFLINE
        if names is UNKNOWN:
            return OFFLINE if self._patient else OK
        if os.path.basename(path).casefold() in names:
            return OK
        # Not there. That the drive is up may be an answer of seconds ago, and a drive just unplugged
        # must not read as files deleted: ask it again, once, before calling anything gone.
        up = self._still_up(root)
        if up is None:  # too busy to say: for a page, a listing with other files in it settles it
            return GONE if names and not self._patient else OFFLINE
        return GONE if up else OFFLINE


    def missing(self, path: str) -> bool:
        """Whether this one file is surely not there: asked of the file itself, no folder listed.
        False when its drive is away or too busy to say."""
        def ask() -> bool:
            try:
                os.stat(path)
            except (FileNotFoundError, NotADirectoryError):
                return True
            except OSError:
                pass
            return False

        return run_with_timeout(ask, 5.0) is True and self._still_up(self.root_of(path)) is True

    def size(self, path: str) -> int | None:
        """The file's size as its folder's listing gave it, no drive asked; None when it is not known."""
        names = self._names.get(os.path.dirname(path))
        return names.get(os.path.basename(path).casefold()) if isinstance(names, dict) else None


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
    duration: float = 0.0  # seconds, 0: not a video or not known


@dataclass(frozen=True)
class Pair:
    id: int  # arrival_copies
    match: str  # "exact" | "near" | "longer"
    new: Side  # the side recorded as the new one ("new" / "there" in api/routes/inbox.py)
    there: Side
    other_folder: str  # the folder outside, as the user knows it


@lru_cache(maxsize=256)
def _bin_at(root: str) -> bool:
    return recycle_bin_supported(Path(root))


def _facts(libraries, paths: list[str]) -> dict[str, dict]:
    """Size, date, pixels and length of these files from the index, so a file on a drive that is away
    still has them. Keyed by path as given."""
    by_root: dict[str, list[str]] = {}
    roots = Roots(str(lib.root) for lib in libraries)
    for p in dict.fromkeys(paths):
        if above := roots.above(p):
            by_root.setdefault(above[0], []).append(p)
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
    videos = video_facts(libraries)
    for p in paths:
        if (v := videos.get(os.path.normcase(p))) is not None:
            f = out.setdefault(p, {})
            f["width"], f["height"], f["duration"], f["size"], f["mtime"] = v
    return out


def video_facts(libraries) -> dict[str, tuple[int, int, float, int, float]]:
    """Normcased path -> width, height, seconds, size and date of every fingerprinted video: the files
    table has not the first three, and no row at all for a video no other file shares its size with."""
    from mediamind.core import whos_who_cache

    return whos_who_cache.memo(("video-facts",), lambda: {
        v.key: (v.signature.width, v.signature.height, v.signature.duration, v.size, v.mtime)
        for v in video_prints.load(libraries)})


def _same_size(match: str, new: Side, there: Side) -> tuple[Side, Side]:
    """Exact copies have one size in pixels: the side whose own was never recorded takes the other's."""
    if match == "exact" and bool(new.width) != bool(there.width):
        known = new if new.width else there
        fill = lambda s: replace(s, width=known.width, height=known.height, duration=known.duration)
        return (new, fill(there)) if known is new else (fill(new), there)
    return new, there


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
    seen, live, inside = set(), [], _prefix(root)
    for r in rows:
        a, b = os.path.normcase(r["path"]), os.path.normcase(r["other_path"])
        key = frozenset((a, b))
        if a == b or key in seen or a.startswith(inside) == b.startswith(inside):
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
                    state == OK and _bin_at(presence.root_of(path)), f.get("duration") or 0.0)

    out = []
    for r in live:
        new, there = side(r["path"], r["states"][0], r["size"] or 0), side(r["other_path"], r["states"][1], r["size"] or 0)
        outside = there if new.inside else new
        lib_id = r["other_library_id"] if outside is there else r["library_id"]
        match = MATCH.get(r["kind"], "near")
        out.append(Pair(r["id"], match, *_same_size(match, new, there), other_folder(registry, outside.path, lib_id)))
    return out


_asked_dead: dict[int, float] = {}  # open pair -> when its files were last asked for


def close_dead(registry, root: str) -> int:
    """End the open pairs of this folder that lost a file. Until then only a listing hid them, so
    after a restart sets the user had answered days ago were back (2026-12-25). A pair whose file
    comes back is found again."""
    presence, inside, until = Presence(registry.list(), patient=True), _prefix(root), time.monotonic() + CLOSE_SECONDS
    gp = gp_store.open_global_db()
    try:
        rows = [(r["id"], *sorted((r["path"], r["other_path"]), key=lambda p: not os.path.normcase(p).startswith(inside)))
                for r in gp.execute("SELECT id, path, other_path FROM arrival_copies WHERE resolved IS NULL")
                if time.monotonic() - _asked_dead.get(r["id"], float("-inf")) > ASK_DEAD_SECONDS
                and any(os.path.normcase(p).startswith(inside) for p in (r["path"], r["other_path"]))]
        known: dict[str, bool] = {}

        def missing(path: str) -> bool:
            if path not in known:
                known[path] = presence.missing(path)
            return known[path]

        dead = []
        for row_id, mine, other in rows:
            if time.monotonic() > until:
                break
            _asked_dead[row_id] = time.monotonic()
            if missing(mine) or missing(other):
                dead.append(row_id)
        for row_id in dead:
            inbox_writes.resolve_arrival_copy(gp, row_id, "stale")
        gp.commit()
    finally:
        gp.close()
    if dead:
        logger.info("Copies in other folders: %d of %d open pairs closed, a file of each is gone", len(dead), len(rows))
    return len(dead)


def settled(registry):
    """rank(path) for keeper.choose: 3 in someone's own folder, 2 in a folder of sorted people, 0 in
    one that pictures arrive in, 1 anywhere else."""
    from mediamind.core.placement import primary_folders

    gp = gp_store.open_global_db()
    try:
        homes = Roots(primary_folders(gp).values())
    finally:
        gp.close()
    roles = {str(lib.root): lib.role for lib in registry.list() if lib.role}
    folders = Roots(roles)
    by_role = {folder_role.PEOPLE: 2, folder_role.INBOX: 0}

    def rank(path: str) -> int:
        if homes.above(path):
            return 3
        return next((by_role.get(roles[f], 1) for f in folders.above(path)), 1)

    return rank


def _pair_key(a: str, b: str) -> frozenset[str]:
    return frozenset((os.path.normcase(a), os.path.normcase(b)))


def record_folder(registry, library_id: str, say=lambda text: None) -> int:
    """Find and keep every pair between this folder's files and other folders', from the index.
    Pairs the user said to keep are not asked about again. Returns how many are new. `say(text)`
    hears what it is doing, for the screen."""
    from mediamind.core import dedupe, video_copies
    from mediamind.core.arrivals import record_copies

    lib = registry.get(library_id)
    if lib is None:
        return 0
    started = time.monotonic()
    at, took = started, []

    def done(step: str) -> None:
        nonlocal at
        now = time.monotonic()
        took.append(f"{step} {now - at:.1f}")
        at = now

    say("Looking for copies in your other folders")
    close_dead(registry, str(lib.root))
    done("gone files")
    fingerprints.flush()
    conn = open_library_db(lib.root)
    try:
        dedupe.relabel_same_videos(conn, Path(lib.root))
        # Every file of the folder is in the batch, and find_copies never pairs two of a batch:
        # what it finds is outside the folder.
        rows = conn.execute("SELECT path, kind, content_hash, size, phash FROM files WHERE content_hash IS NOT NULL").fetchall()
    finally:
        conn.close()
    arrivals = [fingerprints.Arrival(str(lib.root / r["path"]), r["content_hash"], r["size"] or 0, r["phash"], library_id)
                for r in rows]
    gp = gp_store.open_global_db()
    try:
        exists = StillThere(registry)
        done("own sets")
        found = fingerprints.find_copies(gp, arrivals, exists)
        gp.commit()
        done("files")
        # Answered or waiting already: not asked about again, and nothing is read for it again.
        known = {_pair_key(r["path"], r["other_path"]) for r in gp.execute(
            "SELECT path, other_path FROM arrival_copies WHERE resolved = 'kept' OR resolved IS NULL")}
        hashes = {os.path.normcase(str(lib.root / r["path"])): r["content_hash"] for r in rows if r["kind"] == KIND_VIDEO}
        found += video_copies.find(registry, library_id, lambda key: key.startswith(_prefix(str(lib.root))), hashes, exists,
                                   known | {_pair_key(c.arrival.path, c.other_path) for c in found},
                                   size_of=exists.size, say=say)
        done("videos")
        fresh = []
        for c in found:
            key = _pair_key(c.arrival.path, c.other_path)
            if key not in known:
                known.add(key)
                fresh.append(c)
        new = sum(c["added"] for c in record_copies(gp, registry, library_id, fresh))
        done("saving")
    finally:
        gp.close()
    say("Reading the sizes of the copies found")
    measured = _measure(registry, str(lib.root), exists.presence)
    done("picture sizes")
    logger.info("Copies in other folders: %d files of %s compared in %.1f s, %d pairs, %d new, %d pictures measured (seconds: %s)",
                len(arrivals), lib.name, time.monotonic() - started, len(found), new, measured, ", ".join(took))
    return new


def _measure(registry, root: str, presence: Presence) -> int:
    """Pictures of this folder's open pairs that were indexed before their size in pixels was kept:
    read once from the file's header, so both sides of a comparison say it. What a slow drive leaves
    over is read by the next check."""
    from mediamind.core.dedupe import _image_dimensions

    by_folder: dict[str, set[str]] = {}
    roots = Roots(str(lib.root) for lib in registry.list())
    for p in pairs(registry, root, presence):
        for s in (p.new, p.there):
            if not s.width and s.state == OK and s.kind == KIND_IMAGE:
                if above := roots.above(s.path):
                    by_folder.setdefault(above[0], set()).add(s.path)
    done, until = 0, time.monotonic() + MEASURE_SECONDS
    for folder, paths in by_folder.items():
        def read(path: str):
            return None if time.monotonic() > until else run_with_timeout(lambda: _image_dimensions(Path(path)), 5.0)

        with ThreadPoolExecutor(picture_readers(folder), thread_name_prefix="measure") as pool:
            sizes = {path: got for path, got in zip(paths, pool.map(read, paths)) if isinstance(got, tuple) and got[0]}
        try:
            conn = open_library_db(Path(folder))
        except (LibraryOffline, OSError):
            continue
        try:
            for path, (width, height) in sizes.items():
                if (file_id := file_id_for(conn, relative(path, folder))) is not None:
                    set_picture_size(conn, file_id, width, height)
                    done += 1
            conn.commit()
        finally:
            conn.close()
    return done


class StillThere:
    """exists(path, library_id) for fingerprints.find_copies. A drive that is away is answered from
    the index, which drops a file once it is seen to be gone; the fingerprints alone do not."""

    def __init__(self, registry) -> None:
        self.presence = Presence(registry.list(), patient=True)
        self.size = self.presence.size
        self._registry = registry
        self._indexed: dict[str, set[str]] = {}

    def _in_index(self, path: str, library_id: str | None) -> bool:
        lib = self._registry.get(library_id) if library_id else None
        if lib is None or not under(path, str(lib.root)):
            return False
        if library_id not in self._indexed:
            try:
                conn = open_library_db(lib.root)
            except (LibraryOffline, OSError):
                return False
            try:
                self._indexed[library_id] = {r["path"].casefold() for r in conn.execute("SELECT path FROM files")}
            finally:
                conn.close()
        return relative(path, str(lib.root)).casefold() in self._indexed[library_id]

    def __call__(self, path: str, library_id: str | None) -> bool | None:
        state = self.presence.state(path)
        if state == OFFLINE:
            # Never False: a drive that can't be read is no reason to forget a fingerprint.
            return None if self._in_index(path, library_id) else fingerprints.SKIP
        return state == OK


class Recheck:
    """Runs `record_folder` in the background, one folder at a time, each asked-for folder once."""

    def __init__(self, registry, done=lambda: None, task=lambda folder: contextlib.nullcontext()) -> None:
        """`task(folder)`: a context that shows the work on screen while it runs."""
        self._registry, self._done, self._task = registry, done, task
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
            while stand_aside():  # the next move needs the drive more; this runs again after it
                time.sleep(1)
            foreground.wait_for_pages()
            try:
                lib = self._registry.get(library_id)
                with self._task(str(lib.root) if lib is not None else ""):
                    new = record_folder(self._registry, library_id)
                if new:
                    self._done()
            except Exception:
                logger.exception("Copies in other folders: %s could not be compared", library_id)
