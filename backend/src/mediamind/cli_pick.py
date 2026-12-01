"""`mediamind faces names` and `mediamind faces closest`: Who's who's "It's someone else" choices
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


def add_parsers(faces) -> list:
    n = faces.add_parser("names", help="everyone named in any folder, by the folder they belong to")
    n.add_argument("folder")
    n.set_defaults(func=cmd_names)
    c = faces.add_parser("closest", help="who else a face looks like (the people It's someone else offers first)")
    c.add_argument("folder")
    c.add_argument("face_id", type=int)
    c.add_argument("--limit", type=int, default=5)
    c.set_defaults(func=cmd_closest)
    return [n, c]
