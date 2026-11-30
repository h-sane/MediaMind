"""`mediamind folder role` and `mediamind faces move-out`: inboxes on the command line (see
core/folder_role.py and api/routes/folder_inbox.py; the same code the app runs)."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from pathlib import Path

from mediamind.core.jobs import Job, JobContext
from mediamind.core.libraries import LibraryRegistry

logger = logging.getLogger("mediamind.cli")


def _lib(registry: LibraryRegistry, folder: str):
    lib = registry.find(Path(folder).resolve())
    if lib is None:
        logger.error("%s isn't scanned yet; run: mediamind faces scan", folder)
    return lib


def cmd_role(args) -> int:
    from mediamind.api.routes.folder_inbox import role_of
    from mediamind.cli import _emit
    from mediamind.core.folder_role import ROLES

    registry = LibraryRegistry()
    lib = _lib(registry, args.folder)
    if lib is None:
        return 2
    if args.role:
        lib = registry.set_role(lib.id, None if args.role == "auto" else args.role)
        logger.info("folder role: %s is now %s", lib.name, args.role)
    out = role_of(registry, lib)
    _emit({"folder": lib.name, **out, "kinds": "/".join(ROLES)}, args.json)
    return 0


def cmd_move_out(args) -> int:
    """Move an inbox's named pictures into their people's folders: one person (--person) or
    everyone ready. A dry run without --yes."""
    from mediamind.api.routes.folder_inbox import _plan
    from mediamind.cli import _emit
    from mediamind.core import placement
    from mediamind.store import global_people as gp_store

    registry = LibraryRegistry()
    lib = _lib(registry, args.folder)
    if lib is None:
        return 2
    job = Job(id=f"cli-{uuid.uuid4().hex[:8]}", library_id=lib.id, type="people-move", state="running", triggered_by="cli")
    ctx = JobContext(job, threading.Event(), None, None)
    logger.info("Job %s started (inbox move-out%s, %s)", job.id, ", one person" if args.person else "",
                "for real" if args.yes else "dry run")
    started = time.monotonic()
    moves, there, summary = _plan(registry, lib, args.person, ctx)
    out = {"folder": lib.name, "to_move": summary["moves"], "folders": len(summary["destinations"]),
           "already_in_their_folder": summary["already_there"], "group_pictures_waiting": summary["groups_waiting"]}
    if args.yes and moves:
        gp = gp_store.open_global_db()
        try:
            last = [0.0]

            def progress(done: int, total: int) -> None:  # a line every 10 seconds, and the last one
                if done == total or time.monotonic() - last[0] >= 10:
                    last[0] = time.monotonic()
                    logger.info("moving %d/%d", done, total)

            res = placement.execute_moves(gp, registry, moves, label="inbox-cli", on_progress=progress)
        finally:
            gp.close()
        out |= {"moved": res["moved"], "errors": len(res["errors"])}
    logger.info("Job %s finished in %.1fs", job.id, time.monotonic() - started)
    _emit(out | ({} if args.yes else {"dry_run": "add --yes to move them"}), args.json)
    return 1 if out.get("errors") else 0


def add_parsers(sub, faces) -> list:
    folder = sub.add_parser("folder", help="what kind of folder this is").add_subparsers(dest="cmd", required=True)
    r = folder.add_parser("role", help="show (or set) whether a folder is an inbox or a people folder")
    r.add_argument("folder")
    r.add_argument("role", nargs="?", choices=("inbox", "people", "auto"), help="auto: let MediaMind guess")
    r.set_defaults(func=cmd_role)
    m = faces.add_parser("move-out", help="move an inbox's named pictures into their people's folders "
                                          "(dry run without --yes; undo in the app)")
    m.add_argument("folder")
    m.add_argument("--person", help="only this person's pictures")
    m.add_argument("--yes", action="store_true", help="really move the files")
    m.set_defaults(func=cmd_move_out)
    return [r, m]
