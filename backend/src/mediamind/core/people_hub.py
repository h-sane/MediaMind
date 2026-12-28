"""The People page's one read of the index (docs/PEOPLE_TAB_V3_DESIGN.md).

A snapshot holds everyone (who is who comes from `people_overview`, the same rule the rest of the
app uses), the files each person is seen in, everyone's own folder and the folder tree. It is made
once and kept until the index changes, so opening a person, ticking several people or walking the
folders is a lookup in memory, never a new pass over the index.

Freshness: `PRAGMA data_version` on one kept connection changes whenever any other connection or
process commits, the layout and folder list files are checked by their change time, and what the
user wrote through another process by its mark (core/marks.py). A page being opened never waits for
a rebuild: it asks with `kept_ok`, gets the snapshot there is (or, right after a start, the last
run's people from disk) and asks again for a fresh one, which waits only for what the user
changed; a change behind the page (a scan, the watcher) is rebuilt in the background.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import defaultdict, deque
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from mediamind.config import app_data_dir, people_layout_path, replace_file
from mediamind.core import folder_choices, foreground, kept_answers, marks, people_files, placement
from mediamind.core.faces.clustering import DEFAULT_EPS
from mediamind.core.faces.teach import name_key
from mediamind.core.libraries import REGISTRY_FILENAME, LibraryRegistry
from mediamind.core.people_overview import Entry, load_overview, read_people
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
    last: float = 0.0  # when the newest file they are in was last changed
    again: int | None = None  # no name and one file only: in how many other files their face turns up
    faces: list[tuple[str, int]] = field(default_factory=list)  # (folder id, face id) to show them by, best first

    @property
    def ref(self) -> str:
        """How the app remembers a person: by name where there is one, since an entry's id follows
        its first folder and changes with it."""
        return self.tag_key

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
    by_ref: dict[str, str] = field(default_factory=dict)  # Person.ref -> entry id
    tops: dict[people_files.DirKey, str] = field(default_factory=dict)  # top folder -> its library id
    insights: dict[str, dict] | None = None  # person_faces.overview, made when first asked
    named_in: dict[int, list[str]] | None = None  # file -> the named people in it, worked out when first asked

    def find(self, ref: str) -> Person | None:
        """By entry id, by ref, or by the number of any person joined into the entry (the sidebar
        lists the people of one folder, who may be one with somebody of another)."""
        if ref.startswith("n:"):
            ref = "n:" + name_key(ref[2:])
        found = self.people.get(ref) or self.people.get(self.by_ref.get(ref, ""))
        number = ref.rpartition(":")[2]
        if found is None and ref.startswith("p:") and number.isdigit():
            found = next((p for p in self.people.values()
                          if any(m.local_person_id == int(number) for m in p.entry.members)), None)
        return found

    def library_of(self, file_id: int) -> str | None:
        """The outermost registered folder holding the file."""
        return self.tops.get(self.tree.top(file_id))

    def people_in(self, file_id: int) -> list[str]:
        if self.named_in is None:
            found: dict[int, list[str]] = {}
            for i, p in self.people.items():
                if p.entry.name:
                    for f in p.seen:
                        found.setdefault(f, []).append(i)
            self.named_in = found
        return self.named_in.get(file_id, [])


class NotOneIndex(RuntimeError):
    """The People page reads the one index; an app still on per-folder indexes has none."""


_lock = threading.Lock()  # guards the state below; never held while building
_building = threading.Lock()  # one build at a time
_aside: threading.Thread | None = None
_snapshot: Snapshot | None = None
_files: tuple[tuple, tuple] | None = None  # (index and folder list it was read at, _files_side); under _building
_who: tuple[tuple, tuple] | None = None  # the same for people_overview.read_people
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
            _mtime(people_layout_path()), _mtime(data / REGISTRY_FILENAME), marks.at(marks.WRITTEN))


def is_current(snap: Snapshot) -> bool:
    return not _dirty and snap.stamp == _stamp()


def snapshot(registry: LibraryRegistry, layout: PeopleLayoutStore, kept_ok: bool = False) -> Snapshot:
    """The snapshot to answer from. The first read, and the first after a change made through the
    app (a name, a merge, a move), wait for a fresh one, unless `kept_ok`: the caller shows what
    there is and asks again. A change made behind the page (a scan, the watcher, another program)
    is picked up in the background: the page keeps answering at once from the snapshot it has,
    and the next read gets the new one."""
    global _snapshot, _dirty
    if not reads_unified():
        raise NotOneIndex()
    with _lock:
        snap = _snapshot
        usable = snap is not None and snap.stamp[0] == str(app_data_dir())
        by_user = usable and (_dirty or snap.stamp[-1] != marks.at(marks.WRITTEN))
        if usable and (kept_ok or not by_user):
            if by_user or snap.stamp != _stamp():
                _refresh_aside(registry, layout, at_once=by_user)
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


def at_hand() -> Snapshot | None:
    """The snapshot there is, however old, without starting a new one: for a read that takes from it
    only which files are someone's."""
    with _lock:
        snap = _snapshot
    return snap if snap is not None and snap.stamp[0] == str(app_data_dir()) else None


def _refresh_aside(registry: LibraryRegistry, layout: PeopleLayoutStore, at_once: bool = False) -> None:
    """Start one background rebuild, at most every REBUILD_AFTER_S seconds (a scan writes all the
    time) unless `at_once`. Called with _lock held."""
    global _aside, _dirty
    if (_aside is not None and _aside.is_alive()) or (
            not at_once and _snapshot is not None and time.monotonic() - _snapshot.built_at < REBUILD_AFTER_S):
        return
    if at_once:
        _dirty = False

    def run() -> None:
        global _snapshot
        try:
            with foreground.turn() if at_once else foreground.behind_pages(), _building:
                snap = _build(registry, layout)
            with _lock:
                if _snapshot is None or snap.built_at > _snapshot.built_at:
                    _snapshot = snap
        except Exception:
            logger.exception("People snapshot rebuild failed; the page keeps the one it has")

    _aside = threading.Thread(target=run, name="people-snapshot", daemon=True)
    _aside.start()


def ready() -> bool:
    """Whether this process has a snapshot at all, fresh or not."""
    with _lock:
        return _snapshot is not None and _snapshot.stamp[0] == str(app_data_dir())


def warm(registry: LibraryRegistry, layout: PeopleLayoutStore) -> None:
    """Make the first snapshot behind whatever is on screen, so the page finds it ready."""
    global _aside
    if not reads_unified():
        return
    with _lock:
        if _snapshot is None and (_aside is None or not _aside.is_alive()):
            _refresh_aside(registry, layout)


def _kept_file() -> Path:
    return app_data_dir() / "kept_answers" / "people.json"


def last_run() -> bytes | None:
    """/overview as the last run of the app gave it, for the first look after a start."""
    try:
        code, _, body = _kept_file().read_bytes().partition(b"\n")
    except OSError:
        return None
    return body if code == str(kept_answers.code_version()).encode() else None


def keep_for_next_start(body: bytes) -> None:
    path = _kept_file()
    aside = path.with_suffix(f".{threading.get_ident()}.part")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        aside.write_bytes(str(kept_answers.code_version()).encode() + b"\n" + body)
        replace_file(aside, path)
    except OSError:  # a full disk, a virus scanner: the next start works it out
        logger.warning("The people could not be kept for the next start", exc_info=True)
        aside.unlink(missing_ok=True)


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
    unified_overview.app_wide().close()  # made, and every folder adopted
    # One after the other: side by side the two only take Python's turn from each other.
    # A pin, a tag or a collection changes no file and no face: then what was read last time holds.
    global _files, _who
    read_at = stamp[:2] + stamp[3:4]
    if _who is None or _who[0] != read_at:
        _who = (read_at, read_people(registry))
    entries, forest, collections, pins, hidden = load_overview(registry, layout, _who[1])
    lap("who is who", t)
    if _files is None or _files[0] != read_at:
        _files = (read_at, _files_side())
    tree, roots, seen, kept_homes, shown, side_timings = _files[1]
    tree = tree.unmarked()
    timings.update(side_timings)
    t = time.monotonic()
    with closing(gp_store.open_global_db()) as gp:
        chosen = placement.primary_folders(gp)
    lib_paths = {lib.id: lib.path for lib in registry.list()}
    tops = {key: lib_id for lib_id, path in lib_paths.items() if (key := tree.locate(path)) in tree.tops}
    when = tree.when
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
        person.last = max((when.get(f, 0.0) for f in person.all_files), default=0.0)
        # A face the user confirmed says who it is better than the biggest one filed by itself.
        person.faces = [(tops[top], face) for _, face, file in sorted((shown[p] for p in pids if p in shown), reverse=True)[:1]
                        if (top := tree.top(file)) in tops]
        person.faces += [(m.library_id, f) for m in sorted(e.members, key=lambda m: -len(m.sample_face_ids))[:2]
                         for f in m.sample_face_ids[:2]]
        people[e.id] = person
        if home_dir is not None:
            homes[home_dir].append(e.id)
    tree.mark_homes(homes)
    lap("people", t)

    t = time.monotonic()
    _seen_again(people)
    lap("seen again", t)

    pairs = sorted({tuple(sorted((e.id, other))) + (round(sim, 4),)
                    for e in entries for other, sim in e.duplicates}, key=lambda p: (-p[2], p[0], p[1]))
    took = time.monotonic() - started
    logger.info("People snapshot: %d people, %d files, %d folders in %.2fs %s",
                len(people), sum(len(d.files) for d in tree.dirs.values()), len(tree.dirs), took, timings)
    snap = Snapshot(built_at=time.monotonic(), stamp=stamp, people=people, pairs=pairs, hidden=hidden,
                    pins=pins, collections=collections, tree=tree, roots=roots, took_s=took, timings=timings,
                    forest=forest, by_ref={p.ref: i for i, p in people.items()}, tops=tops)
    return snap


def _seen_again(people: dict[str, Person]) -> None:
    """For each person without a name who is in one file: in how many other files is their face?
    A face in a new file joins a person by itself only when almost identical, so the files of a
    person don't say it. Only faces nobody has named are looked at, by the bar a scan groups by."""
    unnamed = {m.local_person_id: i for i, p in people.items() if not p.entry.name for m in p.entry.members}
    if not unnamed:
        return
    with closing(open_index()) as conn:
        rows = conn.execute(
            "SELECT f.person_id, f.provider_id, fi.content_hash, f.embedding FROM faces f"
            " JOIN files fi ON fi.id = f.file_id LEFT JOIN persons p ON p.id = f.person_id"
            " WHERE p.name IS NULL AND f.embedding IS NOT NULL AND fi.content_hash IS NOT NULL").fetchall()
    for provider in {r[1] for r in rows}:
        faces = [r for r in rows if r[1] == provider]
        own: dict[str, list[int]] = defaultdict(list)
        for i, r in enumerate(faces):
            if r[0] in unnamed:
                own[unnamed[r[0]]].append(i)
        once = {entry: at for entry, at in own.items() if len({faces[i][2] for i in at}) == 1}
        if not once:
            continue
        units = np.stack([np.frombuffer(r[3], dtype=np.float32) for r in faces])
        units = units / (np.linalg.norm(units, axis=1, keepdims=True) + 1e-12)
        asked = [(entry, i) for entry, at in once.items() for i in at]
        others: dict[str, set[str]] = {entry: set() for entry in once}
        for start in range(0, len(asked), 256):
            chunk = asked[start:start + 256]
            alike = units[[i for _, i in chunk]] @ units.T >= 1.0 - DEFAULT_EPS
            for row, other in zip(*np.nonzero(alike)):
                entry, i = chunk[row]
                if faces[other][2] != faces[i][2]:
                    others[entry].add(faces[other][2])
        for entry, files in others.items():
            people[entry].again = len(files)


def _files_side():
    timings: dict[str, float] = {}
    with closing(open_index()) as conn:
        t = time.monotonic()
        tree = people_files.build_tree(conn)
        roots = {r[0]: r[1] for r in conn.execute("SELECT id, root FROM volumes")}
        timings["folders"] = round(time.monotonic() - t, 4)
        t = time.monotonic()
        seen: dict[int, set[int]] = defaultdict(set)
        plain = conn.cursor()
        plain.row_factory = None
        for pid, fid in plain.execute(
                "SELECT person_id, file_id FROM faces WHERE person_id IS NOT NULL").fetchall():
            seen[pid].add(fid)
        for pid, fid in conn.execute("SELECT t.person_id, f.id FROM manual_tags t JOIN files f "
                                     "ON f.volume_id = t.volume_id AND f.path_key = t.path_key"):
            seen[pid].add(fid)
        kept_homes = {(r[0], r[1]): r[2] for r in conn.execute(
            "SELECT folder_id, person_id, primary_folder_path FROM person_folders "
            "WHERE primary_folder_path IS NOT NULL AND primary_folder_path != ''")}
        # person -> (size, face, file) of the biggest face the user confirmed and lets the matching learn from.
        shown = {r[0]: (r[3], r[1], r[2]) for r in plain.execute(
            """SELECT f.person_id, f.id, f.file_id, MAX((f.bbox_x2 - f.bbox_x1) * (f.bbox_y2 - f.bbox_y1))
               FROM face_assignments a CROSS JOIN files fi ON fi.content_hash = a.content_hash
               CROSS JOIN faces f ON f.file_id = fi.id AND f.person_id = a.person_id
               WHERE a.source = 'user' AND a.learn = 1 GROUP BY f.person_id""").fetchall()}
        timings["faces"] = round(time.monotonic() - t, 4)
    return tree, roots, seen, kept_homes, shown, timings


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
        "id": e.id, "ref": p.ref, "name": e.name, "auto_label": e.auto_label, "keys": e.keys,
        "thumb": f"{member.library_id}/{member.local_person_id}",
        "files": len(p.all_files), "home_files": len(p.home_files), "elsewhere_files": len(p.seen - p.home_files),
        "home": p.home, "tags": p.tags, "folder_tags": p.folder_tags, "last": round(p.last),
        "faces": [f"{library_id}/{face_id}" for library_id, face_id in p.faces],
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
        "families": snap.tree.families(),
        "built_in_ms": round(snap.took_s * 1000),
    }


def families(snap: Snapshot) -> list[dict]:
    """The folder groups, each with its visitors (named people seen in its files whose own folder
    is not inside it, those in the most files first) and its loose folders (the ones right inside
    it that are nobody's own folder, by name)."""
    tree, out = snap.tree, snap.tree.families()
    named = [p for p in snap.people.values() if p.entry.name]
    for family in out:
        key = tree.locate(family["path"])
        inside = set(tree.under(key))
        visitors = [{"id": p.entry.id, "files": n} for p in named
                    if not (p.home_dir == key or (p.home_dir and any(d.key == key for d in tree.ancestors(p.home_dir))))
                    and (n := len(p.seen & inside))]
        family["visitors"] = sorted(visitors, key=lambda v: -v["files"])
        family["loose"] = []
        for child in tree.dirs[key].children:
            d = tree.dirs[child]
            if d.people_below or not d.total:
                continue
            ids = set(tree.under(child))
            here = [p.entry.name for p in snap.people.values() if not ids.isdisjoint(p.seen)]
            family["loose"].append({"path": d.path, "name": d.name, "files": d.total,
                                    "named": sum(1 for n in here if n), "unnamed": sum(1 for n in here if not n),
                                    "duplicates_only": folder_choices.duplicates_only_at(d.path) is not None})
        family["loose"].sort(key=lambda f: f["name"].casefold())
    return out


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
