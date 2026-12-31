"""`mediamind folder role|loose` and `mediamind faces move-out`: inboxes on the command line (see
core/folder_role.py and api/routes/folder_inbox.py; the same code the app runs).
`mediamind inbox list|copy`: the Suggestions page's copies (api/routes/inbox.py)."""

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


def cmd_choices(args) -> int:
    """The folders inside a folder: which are ignored or kept for duplicates only, which are watched.
    With names, changes it."""
    from mediamind.cli import _emit
    from mediamind.core import folder_choices, ignored_folders

    registry = LibraryRegistry()
    try:
        root = ignored_folders.place_of(registry, args.folder)
        ignore, duplicates_only, restore, unwatch, watch = (
            ignored_folders.folders_in(root, names)
            for names in (args.ignore, args.duplicates_only, args.restore, args.unwatch, args.watch))
        folder_choices.change(watch=watch)
        if unwatch:
            ignored_folders.unwatch(registry, unwatch)
        out: dict = {}
        if restore:
            out["files_known_again"] = ignored_folders.restore(registry, restore)
            out["next"] = "their faces come back with the next scan: mediamind faces scan"
        if duplicates_only:
            known, without = ignored_folders.duplicates_only(registry, duplicates_only)
            out["files_whose_faces_left"] = without
            if known:
                out["files_known_again"] = out.get("files_known_again", 0) + known
        if ignore:
            out["files_taken_out"] = ignored_folders.ignore(registry, ignore)
        found = ignored_folders.listing(registry, root)
    except (NotADirectoryError, ValueError) as exc:
        logger.error("%s", exc)
        return 2
    folders = found["folders"]
    _emit({"folder": found["name"], "ignored_itself": bool(found["ignored_by"]), "folders_inside": len(folders),
           "ignored": [f["name"] for f in folders if f["ignored"]],
           "duplicates_only": [f["name"] for f in folders if f["duplicates_only"]],
           "not_watched": [f["name"] for f in folders if not f["watched"] and not f["ignored"]], **out}, args.json)
    return 0


def cmd_loose(args) -> int:
    """What still lies in a folder itself (not in a folder below it), and why: the same counts as
    the line under Who's who's totals (placement.here_breakdown)."""
    from mediamind.cli import _emit
    from mediamind.core import folder_role, placement
    from mediamind.store import global_people as gp_store
    from mediamind.store.db import open_library_db

    registry = LibraryRegistry()
    lib = _lib(registry, args.folder)
    if lib is None:
        return 2
    conn = open_library_db(lib.root)
    gp = gp_store.open_global_db()
    try:
        out = placement.here_breakdown(gp, conn, lib.id, lib.root, args.under, inbox=lib.role == folder_role.INBOX)
    finally:
        gp.close()
        conn.close()
    _emit({"folder": lib.name, "under": args.under or "", **out}, args.json)
    return 0


def cmd_downloading(args) -> int:
    """How many files of a folder are still being downloaded; no scan reads those."""
    from contextlib import closing

    from mediamind.cli import _emit
    from mediamind.core import downloading
    from mediamind.core.scanner import scan_folder
    from mediamind.store.db import open_library_db

    lib = _lib(LibraryRegistry(), args.folder)
    if lib is None:
        return 2
    with closing(open_library_db(lib.root)) as conn:
        whole, arriving = downloading.set_apart(lib.root, list(scan_folder(lib.root)), conn)
    _emit({"folder": lib.name, "downloading": len(arriving), "others": len(whole),
           "bytes_so_far": sum(f.size for f in arriving)}, args.json)
    return 0


def cmd_move_out(args) -> int:
    """Move an inbox's named pictures into their people's folders: one person (--person), several
    (--people) or everyone ready. A dry run without --yes."""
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
    moves, there, summary = _plan(registry, lib, args.person, ctx, people=args.people)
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


def cmd_inbox_list(args) -> int:
    from mediamind.api.routes import inbox
    from mediamind.cli import _emit
    from mediamind.core import unknown_faces
    from mediamind.store import global_people as gp_store

    gp = gp_store.open_global_db()
    try:
        copies, filed, groups = inbox._copies(gp), inbox._filed(gp), unknown_faces.open_groups(gp)
    finally:
        gp.close()
    for c in copies:
        logger.info("copy %d (%s): %s, already in %s", c["id"], c["kind"], Path(c["path"]).name, c["other_folder"])
    _emit({"copies": len(copies), "exact_copies": sum(c["kind"] == "exact" for c in copies),
           "filed_batches": len(filed), "new_faces": len(groups)}, args.json)
    return 0


def cmd_inbox_copy(args) -> int:
    """keep, remove (the copy that arrived) or remove-other (the one already there): a dry run
    without --yes. Removing goes to the Recycle Bin; --permanent only for a drive without one."""
    from fastapi import HTTPException

    from mediamind.api.routes import inbox
    from mediamind.cli import _emit
    from mediamind.store import global_people as gp_store

    gp = gp_store.open_global_db()
    try:
        row = gp.execute("SELECT * FROM arrival_copies WHERE id = ? AND resolved IS NULL", (args.id,)).fetchone()
    finally:
        gp.close()
    if row is None:
        logger.error("No open copy %d; see: mediamind inbox list", args.id)
        return 2
    target = {"keep": None, "remove": row["path"], "remove-other": row["other_path"]}[args.action]
    out = {"copy": args.id, "action": args.action, "removes": Path(target).name if target else None}
    if not args.yes:
        _emit(out | {"dry_run": "add --yes to do it"}, args.json)
        return 0
    try:
        if args.action == "keep":
            inbox.keep_copy(args.id)
        elif args.action == "remove":
            inbox.remove_copy(args.id, args.permanent)
        else:
            inbox.remove_other_copy(args.id, args.permanent)
    except HTTPException as e:
        logger.error("Copy %d: %s", args.id, e.detail)
        return 1
    logger.info("Copy %d: %s done", args.id, args.action)
    _emit(out | {"done": True}, args.json)
    return 0


def cmd_tidy(args) -> int:
    from mediamind.cli import _emit
    from mediamind.core.tidy import tidy

    started = time.monotonic()
    out = tidy(LibraryRegistry(), args.apply)
    logger.info("folder tidy finished in %.1fs", time.monotonic() - started)
    _emit({"mode": "applied" if args.apply else "dry run, nothing changed", "folders_with_data": out.folders,
           "move_records": out.manifests, "thumbnails": out.thumbs, "folders_removed": out.removed,
           "unreachable": len(out.unreachable), "left_alone": out.blocked, "failed": out.errors}, False)
    return 1 if out.errors else 0


def cmd_inbox_clean(args) -> int:
    from mediamind.cli import _emit
    from mediamind.core.arrival_repair import clean

    out = clean(LibraryRegistry(), dry_run=not args.yes)
    _emit(out | ({} if args.yes else {"dry_run": "add --yes to do it"}), args.json)
    return 0


def add_parsers(sub, faces) -> list:
    folder = sub.add_parser("folder", help="what kind of folder this is").add_subparsers(dest="cmd", required=True)
    r = folder.add_parser("role", help="show (or set) whether a folder is an inbox or a people folder")
    r.add_argument("folder")
    r.add_argument("role", nargs="?", choices=("inbox", "people", "auto"), help="auto: let MediaMind guess")
    r.set_defaults(func=cmd_role)
    c = folder.add_parser("choices", help="which folders inside a folder are ignored, kept for duplicates only or left out "
                                          "of its watch; what is ignored leaves MediaMind, no file is touched")
    c.add_argument("folder")
    for name, what in (("ignore", "no scan, no watch, nothing known about them (. for the folder itself)"),
                       ("duplicates-only", "find their copies, but no faces"),
                       ("restore", "faces and duplicates again"), ("unwatch", "leave them out of the watch"),
                       ("watch", "take them into the watch again")):
        c.add_argument(f"--{name}", nargs="+", default=[], metavar="NAME", help=what)
    c.set_defaults(func=cmd_choices)
    lo = folder.add_parser("loose", help="what still lies in a folder itself, not in a folder below it, and why")
    lo.add_argument("folder", help="a scanned folder")
    lo.add_argument("--under", help="a folder inside it, relative to it (the one picked in Who's who)")
    lo.set_defaults(func=cmd_loose)
    dl = folder.add_parser("downloading", help="how many of its files are still downloading (left out of every scan)")
    dl.add_argument("folder", help="a scanned folder")
    dl.set_defaults(func=cmd_downloading)
    m = faces.add_parser("move-out", help="move an inbox's named pictures into their people's folders "
                                          "(dry run without --yes; undo in the app)")
    m.add_argument("folder")
    who = m.add_mutually_exclusive_group()
    who.add_argument("--person", help="only this person's pictures")
    who.add_argument("--people", nargs="+", metavar="NAME", help="only these people's pictures, as one move")
    m.add_argument("--yes", action="store_true", help="really move the files")
    m.set_defaults(func=cmd_move_out)
    inbox = sub.add_parser("inbox", help="what the watched folders picked up (the Suggestions page)").add_subparsers(
        dest="cmd", required=True)
    ls = inbox.add_parser("list", help="copies, filed batches and new faces waiting on Suggestions")
    ls.set_defaults(func=cmd_inbox_list)
    cp = inbox.add_parser("copy", help="answer a copy: keep both, remove the new one, or remove the one already there "
                                       "(dry run without --yes)")
    cp.add_argument("id", type=int)
    cp.add_argument("action", choices=("keep", "remove", "remove-other"))
    cp.add_argument("--yes", action="store_true", help="really do it (removing goes to the Recycle Bin)")
    cp.add_argument("--permanent", action="store_true", help="delete for good, only on a drive without a Recycle Bin")
    cp.set_defaults(func=cmd_inbox_copy)
    cl = inbox.add_parser("clean", help="drop matches made while files were still downloading, and put real copies "
                                        "found earlier on the Duplicates page (dry run without --yes; touches no media)")
    cl.add_argument("--yes", action="store_true", help="really do it")
    cl.set_defaults(func=cmd_inbox_clean)
    t = folder.add_parser("tidy", help="remove the old .mediamind folders inside your folders (dry run without --apply)")
    t.add_argument("--apply", action="store_true", help="copy old move records into app data, then remove the folders")
    t.set_defaults(func=cmd_tidy)
    return [r, c, lo, m, ls, cp, cl, t]
