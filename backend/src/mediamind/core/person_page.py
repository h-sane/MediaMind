"""One person's page: every file they are in and where it lies, who they are seen with, and moving
their files to a folder (docs/PEOPLE_TAB_V4_DESIGN.md).

`page` answers from the People snapshot, so opening someone is a lookup. `places` says why each file
lies where it does, by the rules a move follows (core/placement.py), and is asked for once the page
is on screen: it reads faces and rules. `plan` turns the files the user picked into moves; the
move itself is placement.execute_moves, with its manifest, count check and undo.
"""

from __future__ import annotations

import logging
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

from mediamind.core import folder_role, move_copies, people_files, placement, who
from mediamind.core.faces.teach import name_key
from mediamind.core.people_hub import Person, Snapshot, person_out
from mediamind.store import global_people as gp_store
from mediamind.store.db import open_library_db
from mediamind.store.unified_overview import app_wide

logger = logging.getLogger(__name__)

# Why a file lies where it does. The first two are in their place; "ready" is what Move takes.
HOME = "home"                # in this person's own folder
GROUP_HOME = "group_home"    # with others, in the folder of one of them or the one their rule names
READY = "ready"              # only this person: goes to their folder
READY_GROUP = "ready_group"  # with others: a rule says where it goes
CHECK = "check"              # another face in it needs a look first
GROUP = "group"              # with others, and nobody said where such pictures go
KEPT = "kept"                # with others: the user said to leave it here
NO_FOLDER = "no_folder"      # only this person, who has no folder yet
OTHERS = "others"            # only this person by the faces, but in somebody else's own folder
COPY = "copy"                # would be ready, but their folder has the same file: answered on Duplicates


def _dirs_out(snap: Snapshot, p: Person, dirs: list[str], inboxes: set) -> list[dict]:
    """Each folder with whose it is. `own`: this person's folder, or one inside it."""
    tree, out = snap.tree, []
    for path in dirs:
        key = tree.locate(path)
        d = tree.dirs.get(key) if key else None
        owner = tree.owner(key) if key else None
        homes = tree.dirs[owner].homes if owner else []
        own = p.home_dir is not None and key is not None and (key == p.home_dir or p.home_dir in {
            a.key for a in tree.ancestors(key)})
        above = [a.name for a in reversed(tree.ancestors(key))] if key else []
        out.append({
            "path": path, "name": d.name if d else Path(path).name, "above": above, "own": own,
            "owner": None if own or not homes else snap.people[homes[0]].entry.name,
            "inbox": key is not None and any(a in inboxes for a in (key, *(x.key for x in tree.ancestors(key)))),
        })
    return out


def _relations(snap: Snapshot, p: Person) -> list[dict]:
    """The groups this person's folder is in, nearest first: who else lives there, and the other
    groups beside it."""
    families = snap.tree.families()
    by_path = {f["path"]: f for f in families}
    at = next((f for f in families if p.entry.id in f["homes"]), None)
    out, before = [], None
    while at is not None:
        out.append({
            "path": at["path"], "name": at["name"], "total": at["total"],
            "people": [i for i in at["homes"] if i != p.entry.id],
            "groups": [{"path": f["path"], "name": f["name"], "total": f["total"], "people": f["homes"][:4]}
                       for f in families if f["parent"] == at["path"] and f["path"] != before],
        })
        before = at["path"]
        at = by_path.get(at["parent"] or "")
    return out


def page(conn: sqlite3.Connection, snap: Snapshot, p: Person, registry) -> dict:
    """Everything the page shows first. Files are [id, folder, name, kind, size, changed, others]:
    `folder` an index into `dirs`, `others` indexes into `people`, everyone else named in it."""
    rows = people_files.rows(conn, list(p.all_files), snap.roots)
    inboxes = {snap.tree.locate(lib.path) for lib in registry.list() if lib.role == folder_role.INBOX}
    index: dict[str, int] = {}
    seen_with: Counter = Counter()
    for f in rows["files"]:
        others = [i for i in snap.people_in(f[0]) if i != p.entry.id]
        seen_with.update(others)
        f.append([index.setdefault(i, len(index)) for i in others])
    relations = _relations(snap, p)
    shown = [*index, *(i for r in relations for i in [*r["people"], *(x for g in r["groups"] for x in g["people"])])]
    who = {i: snap.people[i] for i in shown if i in snap.people}
    pinned = set(snap.pins)
    return {
        "ready": True,
        "person": person_out(p, pinned, {k: c["id"] for c in snap.collections for k in c["members"]}),
        "dirs": _dirs_out(snap, p, rows["dirs"], inboxes),
        "files": rows["files"],
        "people": [_brief(snap.people[i]) for i in index],
        "with": [[index[i], n] for i, n in seen_with.most_common()],
        "relations": relations,
        "briefs": {i: _brief(q) for i, q in who.items()},
    }


def _brief(p: Person) -> dict:
    return {"id": p.entry.id, "ref": p.ref, "name": p.entry.name or p.entry.auto_label, "home": p.home,
            "faces": [f"{library}/{face}" for library, face in p.faces]}


# --- where files belong -----------------------------------------------------------------------

def named_files(registry, library_of: dict[int, str]) -> dict[int, placement.NamedFile]:
    """The files with who is named in each, read through the outermost folder holding it."""
    by_library: dict[str, list[int]] = {}
    for f, library_id in library_of.items():
        by_library.setdefault(library_id, []).append(f)
    out: dict[int, placement.NamedFile] = {}
    for library_id, ids in by_library.items():
        lib = registry.get(library_id)
        if lib is None:
            continue
        with closing(open_library_db(lib.root)) as conn:
            out.update({f.file_id: f for f in placement._named_files(conn, library_id, Path(lib.path), ids)})
    return out


def _reason(f: placement.NamedFile, key: str, primaries, rules, settled, owner_of) -> str:
    """Where the file stands. What waits on Duplicates is told apart by the caller (COPY)."""
    if len(f.names) == 1:
        dest = primaries.get(key)
        if dest and placement._under(f, dest):
            return HOME
        if owner_of(f) not in (None, key):
            return OTHERS
        if f.held:
            return CHECK
        return READY if dest else NO_FOLDER
    mine = primaries.get(key)
    if mine and placement._under(f, mine):
        return HOME
    state = placement.group_state(f, primaries, rules, settled)
    if state == "answered":
        rule = rules.get(placement.group_key(set(f.names)))
        return GROUP_HOME if rule is not None and rule.dest and placement._under(f, rule.dest) else KEPT
    return {None: GROUP_HOME, "waiting": GROUP, "rule": READY_GROUP}[state]


def places(snap: Snapshot, p: Person, registry) -> dict:
    """{"why": {file id: reason}, "groups": [...]}: why each of their files lies where it does, and
    for each set of people they are pictured with, where such pictures go."""
    key = name_key(p.entry.name or "")
    with closing(gp_store.open_global_db()) as gp:
        primaries, rules = placement.primary_folders(gp), placement.group_rules(gp)
        picks = placement.group_picks(gp)
        settled = placement.settled_groups(gp)
    named = named_files(registry, {f: library_id for f in p.seen if (library_id := snap.library_of(f)) is not None})

    def owner_of(f) -> str | None:
        return placement.folder_owner(primaries, f.abs_path)

    why: dict[int, str] = {}
    groups: dict[str, dict] = {}
    for file_id, f in named.items():
        if key not in f.names:  # tagged by hand, or the user said No to the face here
            continue
        why[file_id] = _reason(f, key, primaries, rules, settled, owner_of)
        if len(f.names) > 1:
            k = placement.group_key(set(f.names))
            g = groups.setdefault(k, {"key": k, "names": sorted(f.names.values(), key=str.casefold), "files": [], "waiting": 0,
                                      "rule": None, "folders": [], "suggested": None})
            g["files"].append(file_id)
            g["waiting"] += why[file_id] == GROUP
    if key in primaries:
        for file_id in _copies([named[f] for f, reason in why.items() if reason == READY], primaries[key]):
            why[file_id] = COPY
    for k, g in groups.items():
        if (rule := rules.get(k)) is not None:
            g["rule"] = rule.dest or "stay"
        with_folder = [(n, primaries[name_key(n)]) for n in g["names"] if name_key(n) in primaries]
        g["folders"] = [{"name": n, "path": path} for n, path in with_folder]
        if len(with_folder) > 1:
            g["suggested"] = str(placement.default_group_parent([path for _, path in with_folder], Path()))
        homes = [path for _, path in with_folder]
        g["picked"] = picks.get(k)
        g["shared"] = [{"path": path, "group": Path(group).name}
                       for path, group in placement.shared_for(homes, rules.shared)]
        at = placement.common_group(homes)
        g["group_dir"] = str(at) if at is not None and at.name else None
    return {"ready": True, "why": why,
            # Those with something left to decide or to move first, and in one order while it is being done.
            "groups": sorted(groups.values(), key=lambda g: (not any(why[f] in (GROUP, READY_GROUP) for f in g["files"]),
                                                            -len(g["files"]), g["key"]))}


def _copies(files: list[placement.NamedFile], dest: str) -> list[int]:
    """Those whose exact copy in `dest` already waits on Duplicates."""
    out: list[int] = []
    for root in {f.library_root for f in files}:
        moves = [placement.Placement(f, dest) for f in files if f.library_root == root]
        with closing(gp_store.open_global_db()) as gp, closing(open_library_db(root)) as conn:
            listed = move_copies.listed(gp, conn, root, moves)
        out += [m.file.file_id for m in moves if m.file.path in listed]
    return out


# --- moving -----------------------------------------------------------------------------------

def set_home(registry, p: who.Who, path: str | None) -> str | None:
    """Where their files belong, or None for nowhere. Moves nothing. The folder it is stored under is
    the outermost one looked after that holds a file of theirs."""
    with closing(app_wide()) as conn:
        files = [r[0] for r in conn.execute(
            f"SELECT file_id FROM faces WHERE person_id IN ({','.join('?' * len(p.persons))}) LIMIT 1", p.persons)]
        library_id = next(iter(who.outermost(conn, registry, files).values()), None)
    if library_id is None:
        raise LookupError("None of their files is in a folder MediaMind looks after.")
    with closing(gp_store.open_global_db()) as gp:
        return placement.set_primary_folder(gp, library_id, p.persons[0], p.name, p.provider_id, path)


def plan(registry, file_ids: list[int], dest: str, key: str = "") -> tuple[list[placement.Placement], dict]:
    """The files the user picked, as moves to `dest`; what is there already is left out. Counts of
    what the user should know before it: pictures that also show others than `key`, or that come
    out of somebody's own folder."""
    with closing(app_wide()) as conn:
        named = named_files(registry, who.outermost(conn, registry, file_ids))
    with closing(gp_store.open_global_db()) as gp:
        primaries = placement.primary_folders(gp)
        shown = {name_key(g.name): g.name for g in gp_store.list_global_persons(gp)}
    moves, about = [], Counter()
    with_others: Counter = Counter()
    leaving: Counter = Counter()
    for f in named.values():
        if placement._under(f, dest):
            about["there"] += 1
            continue
        moves.append(placement.Placement(f, dest))
        if len(f.names) > 1:
            about["group"] += 1
            with_others.update(n for k, n in f.names.items() if k != key)
        owner = placement.folder_owner(primaries, f.abs_path)
        if owner and not placement.within(primaries[owner], dest):
            leaving[shown.get(owner, owner)] += 1
    return moves, {
        "dest": dest, "moves": len(moves), "already_there": about["there"], "group": about["group"],
        "with": [n for n, _ in with_others.most_common(6)], "leaving": dict(leaving.most_common(6)),
        "missing": len(file_ids) - len(named), "plan_hash": placement.plan_hash(moves),
    }


def move(registry, moves: list[placement.Placement], label: str, ctx) -> dict:
    """The job: copies of what the folder already has stay and are put on Duplicates, the rest is
    moved as one batch that can be undone."""
    moves, there = move_copies.split(moves, lambda d, t, what: ctx.report_progress(d, t, "comparing", what))
    waiting = move_copies.send(registry, there)
    if not moves:
        return {"planned": 0, "moved": 0, "errors": [], "manifest_path": None, "to_duplicates": waiting}
    dest = moves[0].dest
    with closing(gp_store.open_global_db()) as gp:
        result = placement.execute_moves(
            gp, registry, moves, label=label, should_cancel=ctx.cancelled,
            on_progress=lambda d, t: ctx.report_progress(d, t, "moving", moves[min(d, t - 1)].file.abs_path.name, folder=dest))
        if result["moved"] and not result["cancelled"]:
            # Placed by hand: Group pictures does not ask about them again.
            placement.settle_groups(gp, [m.file for m in moves if len(m.file.names) > 1])
    return result | {"to_duplicates": waiting, "dest": dest}
