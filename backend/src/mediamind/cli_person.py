"""`mediamind people show|faces|answer|recheck|home|move`: one person's page on the command line
(core/person_page.py and core/person_faces.py; the same code the app runs). Needs the one index."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections import Counter
from contextlib import closing
from pathlib import Path

from mediamind.core.jobs import Job, JobContext
from mediamind.core.libraries import LibraryRegistry

logger = logging.getLogger("mediamind.cli")


def _person(name: str):
    """(snapshot, the person on its page, the person for an action), or None when there is nobody."""
    from mediamind.cli_people import _find, _snap
    from mediamind.core import who

    snap, _ = _snap()
    ids = _find(snap, [name]) if snap is not None else None
    if not ids:
        return None
    p = snap.people[ids[0]]
    return snap, p, who.find(p.ref)


def _ctx(kind: str) -> JobContext:
    job = Job(id=f"cli-{uuid.uuid4().hex[:8]}", library_id="", type=kind, state="running", triggered_by="cli")
    return JobContext(job, threading.Event(), None, None)


def cmd_show(args) -> int:
    from mediamind.cli import _emit
    from mediamind.core import person_page

    if (found := _person(args.name)) is None:
        return 2
    snap, p, _ = found
    registry = LibraryRegistry()
    with closing(person_page.app_wide()) as conn:
        page = person_page.page(conn, snap, p, registry)
    why = person_page.places(snap, p, registry)
    in_dir = Counter(f[1] for f in page["files"])
    reasons = {i: Counter(why["why"].get(f[0], "tagged") for f in page["files"] if f[1] == i) for i in in_dir}
    for i, n in sorted(in_dir.items(), key=lambda x: (not page["dirs"][x[0]]["own"], -x[1])):
        d = page["dirs"][i]
        logger.info("%5d  %s%s  %s", n, d["path"], "  (own folder)" if d["own"] else f"  ({d['owner']}'s folder)" if d["owner"] else "",
                    ", ".join(f"{r} {c}" for r, c in reasons[i].most_common()))
    for g in why["groups"]:
        logger.info("with %s: %d files, goes to %s", ", ".join(n for n in g["names"] if n != p.entry.name), len(g["files"]), g["rule"] or "(asked)")
    _emit({"person": p.entry.name, "own_folder": p.home or "-", "files": len(page["files"]), "folders": len(page["dirs"]),
           **Counter(why["why"].values())}, args.json)
    return 0


def cmd_faces(args) -> int:
    from mediamind.cli import _emit
    from mediamind.core import person_faces

    if (found := _person(args.name)) is None:
        return 2
    snap, p, _ = found
    seen = person_faces.evidence(snap, p)
    for e in seen["examples"]:
        logger.info("example %d  %s  brought in %d%s%s", e["face_id"], e["name"], e["decides"],
                    "" if e["learn"] else "  (left out)", "  unlike the others" if e["odd"] else "")
    for title, faces in (("filed", seen["filed"]), ("question", seen["questions"])):
        for e in faces[:args.limit]:
            logger.info("%s %s  %s  score %s, closest to example %s", title, ",".join(map(str, e["ids"])), e["name"], e["score"], e["near"])
    _emit({"person": p.entry.name, "examples": len(seen["examples"]), "different_looks": seen["looks"], "needs_score": seen["bar"],
           "filed": len(seen["filed"]), "unsure": seen["unsure"], "questions": len(seen["questions"]), "said_no": seen["refused"]}, args.json)
    return 0


def _recheck(registry, p, args, **how) -> int:
    from mediamind.cli import _emit
    from mediamind.core import person_faces

    started = time.monotonic()
    out = person_faces.recheck(registry, p, ctx=_ctx("people-recheck"), **how)
    _emit(out | {"seconds": round(time.monotonic() - started, 1)}, args.json)
    return 0


def cmd_answer(args) -> int:
    from mediamind.core import person_faces

    if (found := _person(args.name)) is None:
        return 2
    if args.say == person_faces.SOMEONE and not args.who:
        logger.error("Say who it is with --who")
        return 2
    registry, p = LibraryRegistry(), found[2]
    done = person_faces.answer(registry, p, args.faces, args.say, args.who)
    if not done["changed"]:
        logger.error("None of those faces is one of theirs (any more)")
        return 2
    logger.info("%d changed", done["changed"])
    return _recheck(registry, p, args, bare=done["bare"], files=done["files"], more=args.say == person_faces.LEARN) if p.name else 0


def cmd_recheck(args) -> int:
    if (found := _person(args.name)) is None:
        return 2
    return _recheck(LibraryRegistry(), found[2], args, more=args.more)


def cmd_home(args) -> int:
    """Shows their folder, or sets it (--to) or clears it (--none). Moves nothing."""
    from mediamind.cli import _emit
    from mediamind.core import person_page

    if (found := _person(args.name)) is None:
        return 2
    _, p, one = found
    home = p.home
    if args.to or args.none:
        if not one.name:
            logger.error("Name this person first")
            return 2
        if args.to and not Path(args.to).is_dir():
            logger.error("Pick a folder that exists")
            return 2
        try:
            home = person_page.set_home(LibraryRegistry(), one, str(Path(args.to).resolve()) if args.to else None)
        except (LookupError, ValueError) as e:
            logger.error("%s", e)
            return 2
    _emit({"person": p.entry.name, "home": home}, args.json)
    return 0


def cmd_move(args) -> int:
    """Their files that are ready (or, with --all, every file of theirs outside the folder) to their
    own folder or --to. A dry run without --yes."""
    from mediamind.cli import _emit
    from mediamind.core import person_page

    if (found := _person(args.name)) is None:
        return 2
    snap, p, one = found
    registry = LibraryRegistry()
    dest = args.to or p.home
    if not dest or not Path(dest).is_dir():
        logger.error("Pick an existing folder with --to" if args.to else "They have no folder of their own yet; use --to")
        return 2
    why = person_page.places(snap, p, registry)["why"]
    ids = [i for i, reason in why.items() if reason == person_page.READY or (args.all and reason not in (person_page.HOME, person_page.COPY))]
    moves, about = person_page.plan(registry, ids, str(Path(dest).resolve()), one.key)
    out = {"person": p.entry.name, "to": dest, "to_move": about["moves"], "with_others": about["group"],
           "out_of_somebodys_folder": sum(about["leaving"].values())}
    if args.yes and moves:
        res = person_page.move(registry, moves, "person-cli", _ctx("people-move"))
        out |= {"moved": res["moved"], "to_duplicates": res["to_duplicates"], "errors": len(res["errors"])}
    _emit(out | ({} if args.yes else {"dry_run": "add --yes to move them"}), args.json)
    return 1 if out.get("errors") else 0


def add_parsers(people) -> list:
    show = people.add_parser("show", help="one person's files folder by folder, and why each lies there")
    show.set_defaults(func=cmd_show)
    faces = people.add_parser("faces", help="the faces MediaMind knows a person by, and what it filed from them")
    faces.add_argument("--limit", type=int, default=20, help="how many filed faces and questions to list, least sure first")
    faces.set_defaults(func=cmd_faces)
    answer = people.add_parser("answer", help="say who faces are, or that MediaMind should not learn from them")
    answer.add_argument("--faces", type=int, nargs="+", required=True, help="face numbers from `people faces`")
    answer.add_argument("--say", choices=("yes", "no", "learn", "leave_out", "someone"), required=True)
    answer.add_argument("--who", help="for --say someone: their name")
    answer.set_defaults(func=cmd_answer)
    recheck = people.add_parser("recheck", help="sort a person's faces again by what is known now")
    recheck.add_argument("--more", action="store_true", help="also look through every face nobody named yet")
    recheck.set_defaults(func=cmd_recheck)
    home = people.add_parser("home", help="a person's own folder: show it, set it with --to, clear it with --none")
    where = home.add_mutually_exclusive_group()
    where.add_argument("--to", help="an existing folder")
    where.add_argument("--none", action="store_true", help="no folder of their own")
    home.set_defaults(func=cmd_home)
    move = people.add_parser("move", help="move a person's files to their folder (a dry run without --yes)")
    move.add_argument("--to", help="another folder than their own")
    move.add_argument("--all", action="store_true", help="not only what is ready: pictures with others too")
    move.add_argument("--yes", action="store_true")
    move.set_defaults(func=cmd_move)
    cmds = [show, faces, answer, recheck, home, move]
    for c in cmds:
        c.add_argument("name")
    return cmds
