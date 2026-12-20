"""The People page's one read of the index (docs/PEOPLE_TAB_V3_DESIGN.md).

A snapshot holds everyone (who is who comes from `people_overview`, the same rule the rest of the
app uses), the files each person is seen in, everyone's own folder and the folder tree. It is made
once and kept until the index changes, so opening a person, ticking several people or walking the
folders is a lookup in memory, never a new pass over the index.

Freshness: `PRAGMA data_version` on one kept connection changes whenever any other connection or
process commits, and the layout and folder list files are checked by their change time. A write
request through the engine drops the snapshot at once (api/app.py); any other change is rebuilt
in the background while the page keeps answering, at most every REBUILD_AFTER_S seconds.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from mediamind.config import app_data_dir, people_layout_path
from mediamind.core import foreground, people_files, placement
from mediamind.core.faces.teach import name_key
from mediamind.core.libraries import REGISTRY_FILENAME, LibraryRegistry
from mediamind.core.people_overview import Entry, load_overview
from mediamind.store import global_people as gp_store
from mediamind.store import unified_overview
from mediamind.store import unified_views
from mediamind.store.unified_views import open_index
from mediamind.store.db import reads_unified
from mediamind.store.people_layout import PeopleLayoutStore

logger = logging.getLogger("mediamind.people_hub")

REBUILD_AFTER_S = 5.0
PARTS = ("all", "home", "elsewhere")


@dataclass
class Person:
    entry: Entry
    tag_key: str  # where this person's tags are kept
    tag_keys: list[str]  # every key a tag of theirs may be under
    tags: list[str]
    home: str | None  # their own folder, absolute
    home_dir: people_files.DirKey | None
    folder_tags: list[str]  # the folders above their own, nearest first
    seen: frozenset[int]  # files their face is in, or they were tagged in by hand
    home_files: frozenset[int] = frozenset()

    @property
    def all_files(self) -> frozenset[int]:
        return self.seen | self.home_files


@dataclass
class Snapshot:
    built_at: float
    stamp: tuple
    people: dict[str, Person]
    pairs: list[tuple[str, str, float]]
    hidden: list[Entry]
    pins: list[str]
    collections: list[dict]
    tree: people_files.FileTree
    roots: dict[int, str]
    took_s: float = 0.0
    timings: dict[str, float] = field(default_factory=dict)
    hub_json: bytes | None = None  # the hub answer, made once per snapshot
    forest: list = field(default_factory=list)  # who-is-who's folder groups (the V2 Folders view)
    overview_json: bytes | None = None  # the /overview answer, made once per snapshot


class NotOneIndex(RuntimeError):
    """The People page reads the one index; an app still on per-folder indexes has none."""


_lock = threading.Lock()  # guards the state below; never held while building
_building = threading.Lock()  # one build at a time
_aside: threading.Thread | None = None
_snapshot: Snapshot | None = None
_dirty = True


def forget() -> None:
    """Something was written through the engine: the next read builds afresh."""
    global _dirty
    _dirty = True


def _mtime(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def _stamp() -> tuple:
    data = app_data_dir()
    return (str(data), unified_views.index_version(),
            _mtime(people_layout_path()), _mtime(data / REGISTRY_FILENAME))


def snapshot(registry: LibraryRegistry, layout: PeopleLayoutStore) -> Snapshot:
    """The snapshot to answer from. The first read, and the first after a change made through the
    app (a name, a merge, a tag), wait for a fresh one. A change made behind the page (a scan, the
    watcher, another program) is picked up in the background: the page keeps answering at once
    from the snapshot it has, and the next read gets the new one."""
    global _snapshot, _dirty
    if not reads_unified():
        raise NotOneIndex()
    with _lock:
        snap = _snapshot
        usable = snap is not None and snap.stamp[0] == str(app_data_dir())
        if usable and not _dirty:
            if snap.stamp != _stamp():
                _refresh_aside(registry, layout)
            return snap
        _dirty = False
    with foreground.turn(), _building:
        with _lock:  # another request may have built it while this one waited
            if _snapshot is not None and _snapshot is not snap and _snapshot.stamp == _stamp():
                return _snapshot
        snap = _build(registry, layout)
        with _lock:
            _snapshot = snap
        return snap


def _refresh_aside(registry: LibraryRegistry, layout: PeopleLayoutStore) -> None:
    """Start one background rebuild, at most every REBUILD_AFTER_S seconds (a scan writes all the
    time). Called with _lock held."""
    global _aside
    if (_aside is not None and _aside.is_alive()) or (
            _snapshot is not None and time.monotonic() - _snapshot.built_at < REBUILD_AFTER_S):
        return

    def run() -> None:
        global _snapshot
        try:
            with foreground.behind_pages(), _building:
                snap = _build(registry, layout)
            with _lock:
                if _snapshot is None or snap.built_at > _snapshot.built_at:
                    _snapshot = snap
        except Exception:
            logger.exception("People snapshot rebuild failed; the page keeps the one it has")

    _aside = threading.Thread(target=run, name="people-snapshot", daemon=True)
    _aside.start()


def retag(snap: Snapshot, person_id: str, tags: list[str]) -> None:
    with _lock:
        snap.people[person_id].tags = tags
        snap.hub_json = None
        snap.overview_json = None


def settle(timeout: float = 30.0) -> None:
    """Wait for a background rebuild to finish (tests, the benchmark)."""
    aside = _aside
    if aside is not None:
        aside.join(timeout)


def _build(registry: LibraryRegistry, layout: PeopleLayoutStore) -> Snapshot:
    started = time.monotonic()
    stamp = _stamp()  # taken first: a change made while building is seen by the next read
    timings: dict[str, float] = {}

    def lap(name: str, since: float) -> float:
        now = time.monotonic()
        timings[name] = round(now - since, 4)
        return now

    t = time.monotonic()
    unified_overview.app_wide().close()  # made and every folder adopted once, before two readers start
    with ThreadPoolExecutor(max_workers=1) as pool:
        # The files side reads on its own connection while who-is-who is worked out (SQLite lets
        # go of Python's lock while it reads, so the two overlap).
        files_side = pool.submit(_files_side)
        entries, forest, collections, pins, hidden = load_overview(registry, layout)
        lap("who is who", t)
        tree, roots, seen, kept_homes, side_timings = files_side.result()
    timings.update(side_timings)
    t = time.monotonic()
    with closing(gp_store.open_global_db()) as gp:
        chosen = placement.primary_folders(gp)
    lib_paths = {lib.id: lib.path for lib in registry.list()}
    stored_tags = layout.tags()

    people: dict[str, Person] = {}
    homes: dict[people_files.DirKey, list[str]] = defaultdict(list)
    for e in entries:
        pids = sorted({m.local_person_id for m in e.members})
        key = name_key(e.name) if e.name else ""
        home = chosen.get(key) if key else None
        if home is None:
            for m in e.members:
                rel = kept_homes.get((m.library_id, m.local_person_id))
                if rel and m.library_id in lib_paths:
                    home = str(Path(lib_paths[m.library_id], *rel.strip("/").split("/")))
                    break
        home_dir = tree.locate(home)
        tag_key = f"n:{key}" if key else e.id
        tag_keys = [tag_key, *e.keys]
        tags = next((stored_tags[k] for k in tag_keys if k in stored_tags), [])
        folder_tags = [d.name for d in tree.ancestors(home_dir)] if home_dir else []
        person = Person(entry=e, tag_key=tag_key, tag_keys=tag_keys, tags=tags, home=home, home_dir=home_dir,
                        folder_tags=folder_tags, seen=frozenset().union(*(seen.get(p, ()) for p in pids)),
                        home_files=frozenset(tree.under(home_dir)))
        people[e.id] = person
        if home_dir is not None:
            homes[home_dir].append(e.id)
    tree.mark_homes(homes)
    lap("people", t)

    pairs = sorted({tuple(sorted((e.id, other))) + (round(sim, 4),)
                    for e in entries for other, sim in e.duplicates}, key=lambda p: -p[2])
    took = time.monotonic() - started
    logger.info("People snapshot: %d people, %d files, %d folders in %.2fs %s",
                len(people), sum(len(d.files) for d in tree.dirs.values()), len(tree.dirs), took, timings)
    return Snapshot(built_at=time.monotonic(), stamp=stamp, people=people, pairs=pairs, hidden=hidden,
                    pins=pins, collections=collections, tree=tree, roots=roots, took_s=took, timings=timings,
                    forest=forest)


def _files_side():
    timings: dict[str, float] = {}
    with closing(open_index()) as conn:
        t = time.monotonic()
        tree = people_files.build_tree(conn)
        roots = {r[0]: r[1] for r in conn.execute("SELECT id, root FROM volumes")}
        timings["folders"] = round(time.monotonic() - t, 4)
        t = time.monotonic()
        seen: dict[int, set[int]] = defaultdict(set)
        for pid, fid in conn.execute("SELECT person_id, file_id FROM faces WHERE person_id IS NOT NULL"):
            seen[pid].add(fid)
        for pid, fid in conn.execute("SELECT t.person_id, f.id FROM manual_tags t JOIN files f "
                                     "ON f.volume_id = t.volume_id AND f.path_key = t.path_key"):
            seen[pid].add(fid)
        kept_homes = {(r[0], r[1]): r[2] for r in conn.execute(
            "SELECT folder_id, person_id, primary_folder_path FROM person_folders "
            "WHERE primary_folder_path IS NOT NULL AND primary_folder_path != ''")}
        timings["faces"] = round(time.monotonic() - t, 4)
    return tree, roots, seen, kept_homes, timings


# -- answers --------------------------------------------------------------------------------------


def files_of(snap: Snapshot, ids: list[str], part: str = "all", together: bool = False) -> list[int]:
    """File ids for one person (`part`: all, their own folder, or elsewhere) or for several:
    any of them (`together` False) or pictures with all of them (`together` True)."""
    people = [snap.people[i] for i in dict.fromkeys(ids) if i in snap.people]
    if not people:
        return []
    if len(people) == 1:
        p = people[0]
        chosen = {"home": p.home_files, "elsewhere": p.seen - p.home_files}.get(part, p.all_files)
        return list(chosen)
    if together:
        sets = sorted((p.seen for p in people), key=len)  # smallest first: O(smallest x people)
        return list(sets[0].intersection(*sets[1:]))
    return list(frozenset().union(*(p.all_files for p in people)))


def person_out(p: Person, pinned: set[str], in_collection: dict[str, str]) -> dict:
    e = p.entry
    member = e.members[0]
    return {
        "id": e.id, "name": e.name, "auto_label": e.auto_label, "keys": e.keys,
        "thumb": f"{member.library_id}/{member.local_person_id}",
        "files": len(p.all_files), "home_files": len(p.home_files), "elsewhere_files": len(p.seen - p.home_files),
        "home": p.home, "tags": p.tags, "folder_tags": p.folder_tags,
        "pinned": bool(pinned.intersection(e.keys)),
        "collection_id": next((in_collection[k] for k in e.keys if k in in_collection), None),
    }


def hub_json(snap: Snapshot) -> bytes:
    if snap.hub_json is None:
        snap.hub_json = json.dumps(hub_out(snap), ensure_ascii=False, separators=(",", ":")).encode()
    return snap.hub_json


def hub_out(snap: Snapshot) -> dict:
    """Everything the People page shows first, in one answer: O(P) for P people."""
    pinned = set(snap.pins)
    in_collection = {k: c["id"] for c in snap.collections for k in c["members"]}
    people = sorted(snap.people.values(), key=lambda p: (p.entry.name is None,
                                                         (p.entry.name or p.entry.auto_label).casefold()))
    tag_counts: dict[str, list] = {}
    for p in people:
        for tag in dict.fromkeys(p.tags + p.folder_tags):
            tag_counts.setdefault(tag.casefold(), [tag, 0])[1] += 1
    everyone = len(people)
    tags = sorted(([t, n] for t, n in tag_counts.values() if n < everyone or everyone == 1),
                  key=lambda t: (-t[1], t[0].casefold()))
    return {
        "ready": True,
        "people": [person_out(p, pinned, in_collection) for p in people],
        "same_person": [{"a": a, "b": b, "similarity": s} for a, b, s in snap.pairs
                        if a in snap.people and b in snap.people],
        "tags": [{"name": t, "count": n} for t, n in tags],
        "hidden": [{"id": e.id, "name": e.name, "auto_label": e.auto_label, "keys": e.keys} for e in snap.hidden],
        "pins": snap.pins,
        "collections": snap.collections,
        "built_in_ms": round(snap.took_s * 1000),
    }


def folder_out(snap: Snapshot, path: str | None) -> dict:
    """One level of the Folders view: the folder's subfolders as tiles (with who lives in each and
    a few faces), and the files directly in it. O(subfolders + files here)."""
    tree = snap.tree
    if not path:
        key, crumbs, files = None, [], []
        children = tree.tops
    else:
        key = tree.locate(path)
        if key is None:
            return {"found": False, "path": path}
        here = tree.dirs[key]
        crumbs = [{"name": d.name, "path": d.path} for d in reversed([here, *tree.ancestors(key)])]
        children = here.children
        files = here.files
    tiles = []
    for child_key in children:
        d = tree.dirs[child_key]
        if d.total == 0 and d.people_below == 0:
            continue
        faces = _faces_below(tree, child_key, 4)
        tiles.append({"name": d.name, "path": d.path, "files": d.total, "people": d.people_below,
                      "person": d.homes[0] if len(d.homes) == 1 else None,
                      "faces": [snap.people[i].entry.id for i in faces if i in snap.people]})
    return {"found": True, "path": path or "", "crumbs": crumbs, "folders": tiles, "file_ids": files,
            "people_here": [i for k in children for i in tree.dirs[k].homes]}


def _faces_below(tree: people_files.FileTree, key: people_files.DirKey, limit: int) -> list[str]:
    """Up to `limit` people whose own folder is at or below this one, nearest first."""
    out: list[str] = []
    queue = deque([key])
    while queue and len(out) < limit:
        d = tree.dirs[queue.popleft()]
        out.extend(d.homes[: limit - len(out)])
        queue.extend(c for c in d.children if tree.dirs[c].people_below)  # only where someone lives
    return out
