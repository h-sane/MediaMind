"""`mediamind people list|files|tag|export`: the People page on the command line (see
core/people_hub.py and api/routes/people_hub.py; the same code the app runs). Needs the one index.
One person's page is in cli_person.py."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from contextlib import closing

from mediamind.core.jobs import Job, JobContext
from mediamind.core.libraries import LibraryRegistry

logger = logging.getLogger("mediamind.cli")


def _snap():
    from mediamind.core import people_hub
    from mediamind.store.people_layout import PeopleLayoutStore

    layout = PeopleLayoutStore()
    try:
        return people_hub.snapshot(LibraryRegistry(), layout), layout
    except people_hub.NotOneIndex:
        logger.error("The People page needs the one index; this computer still reads each folder's own file")
        return None, layout


def _find(snap, names: list[str]) -> list[str] | None:
    """Person ids for names typed (case does not matter; an id like p:<folder>:<n> works too)."""
    by_name: dict[str, list[str]] = {}
    for pid, p in snap.people.items():
        label = p.entry.name or p.entry.auto_label or ""
        by_name.setdefault(label.casefold(), []).append(pid)
    out = []
    for n in names:
        if n in snap.people:
            out.append(n)
            continue
        hits = by_name.get(n.casefold(), [])
        if len(hits) != 1:
            logger.error("%s: %s", n, "no one by that name" if not hits else f"{len(hits)} people by that name; "
                         "use their id (mediamind people list --json)")
            return None
        out.append(hits[0])
    return out


def cmd_list(args) -> int:
    from mediamind.cli import _emit
    from mediamind.core import people_hub

    snap, _ = _snap()
    if snap is None:
        return 2
    out = people_hub.hub_out(snap)
    q = (args.search or "").casefold()
    shown = [p for p in out["people"] if not q or q in (p["name"] or p["auto_label"] or "").casefold()
             or any(q in t.casefold() for t in p["tags"] + p["folder_tags"])]
    for p in shown:
        logger.info("%s  %s  files %d (own folder %d, elsewhere %d)  tags %s", p["id"], p["name"] or p["auto_label"],
                    p["files"], p["home_files"], p["elsewhere_files"], ", ".join(p["tags"] + p["folder_tags"]) or "-")
    summary = {"people": len(shown), "same_person_pairs": len(out["same_person"]),
               "tags": len(out["tags"]), "built_in_ms": out["built_in_ms"]}
    if args.json:
        summary["list"] = [{k: p[k] for k in ("id", "name", "files", "home_files", "elsewhere_files", "tags",
                                              "folder_tags")} for p in shown]
    _emit(summary, args.json)
    return 0


def cmd_files(args) -> int:
    from mediamind.cli import _emit
    from mediamind.core import people_files, people_hub
    from mediamind.store import unified_overview

    snap, _ = _snap()
    if snap is None:
        return 2
    ids = _find(snap, args.names)
    if ids is None:
        return 2
    started = time.perf_counter()
    found = people_hub.files_of(snap, ids, args.part, args.together)
    with closing(unified_overview.app_wide()) as conn:
        paths = people_files.paths(conn, found)
    for p in paths:
        logger.debug("%s", p)
    if args.list:
        print("\n".join(str(p) for p in paths))
    _emit({"people": len(ids), "part": args.part, "together": args.together, "files": len(found),
           "ms": round((time.perf_counter() - started) * 1000, 1)}, args.json)
    return 0


def cmd_tag(args) -> int:
    from mediamind.cli import _emit

    snap, layout = _snap()
    if snap is None:
        return 2
    ids = _find(snap, [args.name])
    if ids is None:
        return 2
    p = snap.people[ids[0]]
    if args.set is not None:
        wanted = [t for t in args.set.split(",") if t.strip()]
        kept = layout.set_tags(p.tag_key, wanted, [k for k in p.tag_keys if k != p.tag_key])
        logger.info("tags: %s now has %s", p.entry.name or p.entry.auto_label, ", ".join(kept) or "none")
        tags = kept
    else:
        tags = p.tags
    _emit({"person": p.entry.name or p.entry.auto_label, "tags": ", ".join(tags) or "-",
           "folder_tags": ", ".join(p.folder_tags) or "-"}, args.json)
    return 0


def cmd_export(args) -> int:
    from mediamind.cli import _emit
    from mediamind.core import people_export, people_files, people_hub
    from mediamind.store import unified_overview

    snap, _ = _snap()
    if snap is None:
        return 2
    ids = _find(snap, args.names)
    if ids is None:
        return 2
    found = people_hub.files_of(snap, ids, args.part, args.together)
    if not found:
        logger.error("There are no files to export.")
        return 2
    try:
        dest = people_export.check_destination(args.to)
    except people_export.ExportError as e:
        logger.error("%s", e)
        return 2
    with closing(unified_overview.app_wide()) as conn:
        paths = people_files.paths(conn, found)
    job = Job(id=f"cli-{uuid.uuid4().hex[:8]}", library_id="", type="people-export", state="running",
              triggered_by="cli")
    ctx = JobContext(job, threading.Event(), None, None)
    out = people_export.write_zip(paths, dest, ctx)
    _emit({"people": len(ids), **out}, args.json)
    return 1 if out.get("skipped") else 0


def cmd_ghosts(args) -> int:
    from mediamind.cli import _emit
    from mediamind.store import ghost_names, unified_overview

    with closing(unified_overview.app_wide()) as conn:
        keep = not args.all
        names = ghost_names.remove(conn, keep_answered=keep) if args.apply else [
            g.name for g in ghost_names.find(conn, keep_answered=keep)]
    for n in names:
        logger.info("%s", n)
    _emit({"names": len(names), "removed": bool(args.apply)}, args.json)
    return 0


def cmd_group_folders(args) -> int:
    """The folders a group keeps pictures of several of its people in."""
    from pathlib import Path

    from mediamind.core import placement
    from mediamind.store import global_people as gp_store
    from mediamind.store import inbox_writes

    group = str(Path(args.group).resolve())
    gp = gp_store.open_global_db()
    try:
        if args.add:
            path = Path(args.add).resolve()
            if not path.is_dir():
                print(f"Not a folder: {path}")
                return 1
            inbox_writes.add_group_folder(gp, group, str(path))
        if args.remove:
            inbox_writes.remove_group_folder(gp, group, str(Path(args.remove).resolve()))
        gp.commit()
        for folder in placement.group_folders(gp).get(placement._real(group), []):
            print(folder)
    finally:
        gp.close()
    return 0


def add_parsers(sub) -> list:
    from mediamind.core.people_hub import PARTS

    people = sub.add_parser("people", help="the People page: everyone, their files, tags, export").add_subparsers(
        dest="cmd", required=True)
    ls = people.add_parser("list", help="everyone, with how many files each has and their tags")
    ls.add_argument("--search", help="only names or tags containing this")
    ls.set_defaults(func=cmd_list)
    fl = people.add_parser("files", help="a person's files: their own folder and everywhere their face is")
    fl.add_argument("names", nargs="+", help="names (or ids from `people list --json`)")
    fl.add_argument("--part", choices=PARTS, default="all", help="home: their own folder; elsewhere: everything else")
    fl.add_argument("--together", action="store_true", help="several people: only files with all of them")
    fl.add_argument("--list", action="store_true", help="print each file's path")
    fl.set_defaults(func=cmd_files)
    tg = people.add_parser("tag", help="show (or set) a person's tags, like family or friend")
    tg.add_argument("name")
    tg.add_argument("--set", help="comma-separated; an empty string removes them all")
    tg.set_defaults(func=cmd_tag)
    ex = people.add_parser("export", help="zip a person's files (the originals are only read)")
    ex.add_argument("names", nargs="+")
    ex.add_argument("--to", required=True, help="the zip to make; its folder must exist")
    ex.add_argument("--part", choices=PARTS, default="all")
    ex.add_argument("--together", action="store_true")
    ex.set_defaults(func=cmd_export)
    gh = people.add_parser("ghosts", help="names that no face carries any more (listed; --apply removes them)")
    gh.add_argument("--apply", action="store_true", help="remove them (names only, never files)")
    gh.add_argument("--all", action="store_true",
                    help="also names that still have a saved answer or automatic match, but no face")
    gh.set_defaults(func=cmd_ghosts)
    gf = people.add_parser("group-folders", help="folders a group keeps pictures of several of its people in")
    gf.add_argument("group", help="the group's folder, the one holding its people's folders")
    gf.add_argument("--add", help="a folder for those pictures")
    gf.add_argument("--remove", help="take a folder off the list (nothing is deleted)")
    gf.set_defaults(func=cmd_group_folders)
    from mediamind.cli_person import add_parsers as add_person_parsers

    return [ls, fl, tg, ex, gh, *add_person_parsers(people)]
