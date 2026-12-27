"""`mediamind faces names|closest|in-file|strangers|rename|not-them|same-names|merge-names`: Who's who's face choices
on the command line (api/routes/teach_pick.py; the same code the app runs)."""

from __future__ import annotations

import logging

from mediamind.cli_inbox import _lib
from mediamind.core.libraries import LibraryRegistry

logger = logging.getLogger("mediamind.cli")


def cmd_names(args) -> int:
    from mediamind.api.routes.teach_pick import names_for
    from mediamind.cli import _emit

    registry = LibraryRegistry()
    lib = _lib(registry, args.folder)
    if lib is None:
        return 2
    groups: dict[str, list[str]] = {}
    for n in names_for(registry, lib):
        groups.setdefault(n.group or "(no folder)", []).append(n.name)
    _emit({"folder": lib.name, "names": sum(map(len, groups.values())),
           **{g: ", ".join(names) for g, names in sorted(groups.items(), key=lambda g: g[0].casefold())}}, args.json)
    return 0


def cmd_closest(args) -> int:
    from mediamind.api.routes.teach_pick import closest_for
    from mediamind.cli import _emit

    registry = LibraryRegistry()
    lib = _lib(registry, args.folder)
    if lib is None:
        return 2
    out = closest_for(registry, lib, args.face_id, args.limit)
    if out is None:
        logger.error("face %d isn't in %s", args.face_id, lib.name)
        return 2
    _emit({"folder": lib.name, "face": args.face_id,
           "closest": ", ".join(n.name + ("" if n.person_id else " (new here)") for n in out)}, args.json)
    return 0


def cmd_in_file(args) -> int:
    from mediamind.cli import _emit
    from mediamind.core.faces.in_file import faces_in_file, faces_of_path
    from mediamind.store.db import open_library_db

    lib = _lib(LibraryRegistry(), args.folder)
    if lib is None:
        return 2
    if args.face_id.isdigit():
        conn = open_library_db(lib.root)
        try:
            out = faces_in_file(conn, int(args.face_id))
        finally:
            conn.close()
    else:
        out = faces_of_path([lib], str(lib.root / args.face_id))
    if out is None:
        logger.error("no face %s in %s", args.face_id, lib.name)
        return 2
    _emit({"folder": lib.name, "kind": out["kind"], "faces": len(out["faces"]),
           **{str(f["face_id"]): f"{f['name'] or ('no name, maybe ' + f['maybe']['name'] if f['maybe'] else 'no name')}"
              + ("" if f["at"] is None else f" at {f['at']:.0%}") + f", {len(f['face_ids'])} frame(s)"
              for f in out["faces"]}}, args.json)
    return 0


def cmd_strangers(args) -> int:
    """What the stranger rule leaves out in a folder (store/strangers.py). Changes nothing."""
    from mediamind.cli import _emit
    from mediamind.store.db import open_library_db
    from mediamind.store.strangers import strangers

    lib = _lib(LibraryRegistry(), args.folder)
    if lib is None:
        return 2
    conn = open_library_db(lib.root)
    try:
        unnamed = [r[0] for r in conn.execute(
            "SELECT f.id FROM files fi JOIN main.faces f ON f.file_id = fi.id"
            " LEFT JOIN main.persons p ON p.id = f.person_id WHERE p.name IS NULL")]
        passing = strangers(conn, unnamed)
    finally:
        conn.close()
    _emit({"folder": lib.name, "faces without a name": len(unnamed), "strangers": len(passing),
           "worth a look": len(unnamed) - len(passing)}, args.json)
    return 0


def cmd_correct(args) -> int:
    """`rename` and `not-them`: the same corrections the app's screens make."""
    from mediamind.cli import _emit
    from mediamind.core.faces import corrections, teach
    from mediamind.core.faces.in_file import faces_in_file
    from mediamind.store.db import open_library_db

    registry = LibraryRegistry()
    lib = _lib(registry, args.folder)
    if lib is None:
        return 2
    conn = open_library_db(lib.root)
    try:
        if args.name is None:
            changed = corrections.not_them(registry, lib.id, conn, args.face_ids)
            for fid in sorted(set(args.face_ids) - set(changed)):  # no name to take off: No to its open question
                found = faces_in_file(conn, fid)
                if found and found["faces"][0]["maybe"]:
                    changed += teach.not_this_person(conn, [fid], found["faces"][0]["maybe"]["person_id"])
            result = {"folder": lib.name, "faces cleared": len(changed)}
        else:
            corrections.name_faces(registry, lib.id, conn, args.face_ids, name=args.name)
            result = {"folder": lib.name, "now": args.name, "faces named": len(args.face_ids)}
    except ValueError as e:
        logger.error("%s", e)
        return 2
    finally:
        conn.close()
    logger.info("face correction in %s: %s", lib.name, result)
    _emit(result, args.json)
    return 0


def cmd_same_names(args) -> int:
    """Names whose faces look like one person, as the People page asks about them."""
    from mediamind.cli import _emit
    from mediamind.core.people_overview import load_overview
    from mediamind.store.people_layout import PeopleLayoutStore

    entries = load_overview(LibraryRegistry(), PeopleLayoutStore())[0]
    name = {e.id: e.name for e in entries}
    asked = {tuple(sorted((e.id, other))): s for e in entries for other, s in e.duplicates}
    _emit({"pairs": len(asked), **{f"{name[a]} / {name[b]}": f"{s:.2f}" for (a, b), s in asked.items()}}, args.json)
    return 0


def cmd_merge_names(args) -> int:
    from mediamind.cli import _emit
    from mediamind.core.same_person import merge_names

    if not args.yes:
        logger.error("this removes the name %r for good; add --yes to do it", args.drop)
        return 2
    merge_names(LibraryRegistry(), args.keep, args.drop)
    _emit({"kept": args.keep, "removed": args.drop}, args.json)
    return 0


def add_parsers(faces) -> list:
    n = faces.add_parser("names", help="everyone named in any folder, by the folder they belong to")
    n.add_argument("folder")
    n.set_defaults(func=cmd_names)
    c = faces.add_parser("closest", help="who else a face looks like (the people It's someone else offers first)")
    c.add_argument("folder")
    c.add_argument("face_id", type=int)
    c.add_argument("--limit", type=int, default=5)
    c.set_defaults(func=cmd_closest)
    i = faces.add_parser("in-file", help="every distinct face of the file a face is in, and where it is in a video")
    i.add_argument("folder")
    i.add_argument("face_id", help="a face id, or a file's path inside the folder")
    i.set_defaults(func=cmd_in_file)
    t = faces.add_parser("strangers", help="how many faces without a name are people seen only in passing")
    t.add_argument("folder")
    t.set_defaults(func=cmd_strangers)
    r = faces.add_parser("rename", help="say who a face really is, also when it already has a name")
    r.add_argument("folder")
    r.add_argument("name")
    r.add_argument("face_ids", type=int, nargs="+")
    r.set_defaults(func=cmd_correct)
    x = faces.add_parser("not-them", help="take a wrong name off a face and keep it off, or say No to the name it might have")
    x.add_argument("folder")
    x.add_argument("face_ids", type=int, nargs="+")
    x.set_defaults(func=cmd_correct, name=None)
    s = faces.add_parser("same-names", help="names whose faces look like one person")
    s.set_defaults(func=cmd_same_names)
    m = faces.add_parser("merge-names", help="fold one name into another: the second name is removed")
    m.add_argument("keep")
    m.add_argument("drop")
    m.add_argument("--yes", action="store_true")
    m.set_defaults(func=cmd_merge_names)
    return [n, c, i, t, r, x, s, m]
