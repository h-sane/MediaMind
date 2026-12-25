"""MediaMind on the command line, for people and for AI agents.

    mediamind dupes scan  <folder>              find duplicates; results show in the app
    mediamind dupes apply <folder> [--yes]      move exact copies into quarantine
    mediamind dupes groups <folder> [--json]    list the groups and their numbers
    mediamind dupes delete <folder> --group N [--yes]   move EVERY copy of a group (keepers too)
    mediamind dupes undo  <manifest.csv> [--yes]
    mediamind faces scan  <folder> [--watch]    Scan for People; results show in the app
    mediamind faces move-out <inbox> [--person NAME] [--yes]   empty an inbox into people's folders
    mediamind folder role <folder> [inbox|people|auto]         what kind of folder it is
    mediamind folder loose <folder> [--under SUB]              what still lies in it, and why
    mediamind folder downloading <folder>                      how many files are still downloading
    mediamind people list [--search TEXT]                      everyone, their file counts and tags
    mediamind people files NAME... [--part home|elsewhere] [--together]   a person's files
    mediamind people tag NAME [--set family,friend]            show or set a person's tags
    mediamind people export NAME... --to out.zip               zip a person's files

The CLI and the app share one engine and one store: `scan` registers the
folder the way the app's Check button does and runs the app's own duplicate
scan, so the results open in the app's Duplicates page for visual review.

Every command prints a short summary (counts and sizes, no file names);
`--json` prints it as one JSON object. Everything is logged to `cli.log` in
the app's logs folder and to stderr. Exit codes: 0 done, 1 finished with
errors, 2 bad input.

`apply` moves only byte-identical copies (never look-alikes, never a file
marked Keep in the app) into `<folder>/.mediamind/duplicates/<stamp>/` on the
same drive: instant, with no size limit (unlike the Recycle Bin), out of
every later scan, and undoable.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import sys
import threading
import time
import uuid
from pathlib import Path

from mediamind.config import LIBRARY_DATA_DIRNAME, logs_dir
from mediamind.core import folder_choices, kept_answers
from mediamind.core.pathsafe import within
from mediamind.core.dedupe import DEFAULT_NEAR_THRESHOLD, DuplicateFile, keeper_key
from mediamind.core.jobs import Job, JobContext
from mediamind.core.libraries import LibraryRegistry
from mediamind.core.safety import FileOp, ManifestEntry, _write_manifest, execute
from mediamind.logging_setup import configure_logging
from mediamind.store.db import open_library_db
from mediamind.store.duplicates import StoredMember, StoredScan, load_scan, mark_members_trashed
from mediamind.store.file_lookup import same_date

logger = logging.getLogger("mediamind.cli")

# Identities that only mean "looks alike" (or a one-scan placeholder), never "same bytes".
_NOT_BYTE_HASHES = ("phash:", "vhash:", "\x00")


def _gb(n: int) -> str:
    return f"{n / 1024**3:.2f} GB"


def _emit(summary: dict, as_json: bool) -> None:
    logger.info("Result: %s", summary)
    print(json.dumps(summary) if as_json else "\n".join(f"{k}: {v}" for k, v in summary.items()))


def removals(scan: StoredScan, root: Path) -> list[tuple[StoredMember, StoredMember, int]]:
    """(copy to remove, kept copy, group id) for every file byte-identical to a file that stays.
    Look-alikes (identity "phash:..." for pictures, "vhash:..." for videos) are never listed;
    a file marked Keep in the app stays."""
    out = []
    for g in scan.groups:
        by_hash: dict[str, list[StoredMember]] = {}
        for m in g.files:
            if m.resolution != "trashed" and m.content_hash and not m.content_hash.startswith(_NOT_BYTE_HASHES):
                by_hash.setdefault(m.content_hash, []).append(m)
        for same in by_hash.values():
            if len(same) < 2:
                continue
            marked = [m for m in same if m.resolution == "keep"]
            keep = marked[0] if marked else max(same, key=lambda m: keeper_key(DuplicateFile(
                path=root / m.path, size=m.size, mtime=m.mtime, kind=m.kind,
                content_hash=m.content_hash, width=m.width, height=m.height)))
            out += [(m, keep, g.id) for m in same if m is not keep and m.resolution != "keep"]
    return out


def _library_root(folder: str, register: bool) -> Path | None:
    registry = LibraryRegistry()
    path = Path(folder)
    lib = registry.add(path) if register else registry.find(path.resolve())
    return Path(lib.path) if lib else None


def _load(root: Path) -> StoredScan | None:
    conn = open_library_db(root)
    try:
        return load_scan(conn)
    finally:
        conn.close()


def _summary(scan: StoredScan, root: Path) -> dict:
    remove = removals(scan, root)
    return {
        "folder": str(root),
        "duplicate_groups": len(scan.groups),
        "exact_copies_to_remove": len(remove),
        "space_freed": _gb(sum(m.size for m, _, _ in remove)),
        "lookalike_groups_to_review": sum(1 for g in scan.groups if g.match != "exact"),
        "review": "open this folder in MediaMind and choose Duplicates",
    }


def cmd_scan(args) -> int:
    from mediamind.api.routes.scans import _make_dedupe_runner

    try:
        root = _library_root(args.folder, register=True)
    except NotADirectoryError as exc:
        logger.error("Not a folder: %s", exc)
        return 2
    job = Job(id=f"cli-{uuid.uuid4().hex[:8]}", library_id="", type="dedupe", state="running", triggered_by="cli")
    logger.info("Job %s started (dedupe scan from the command line)", job.id)
    started = time.monotonic()
    from mediamind.core import copies

    registry = LibraryRegistry()
    lib = next((x for x in registry.list() if Path(x.root) == root), None)
    elsewhere = (lambda say: copies.record_folder(registry, lib.id, say)) if lib is not None else None
    ctx = JobContext(job, threading.Event(), None, None)
    result = _make_dedupe_runner(root, DEFAULT_NEAR_THRESHOLD, elsewhere)(ctx)
    logger.info("Job %s finished in %.1fs: %s", job.id, time.monotonic() - started, result)
    ctx.log_steps()
    out = _summary(_load(root), root)
    out["copies_in_other_folders"] = len(copies.pairs(registry, str(lib.root))) if lib is not None else 0
    _emit(out, args.json)
    return 0


def cmd_faces_scan(args) -> int:
    """The app's Scan for People, run in this process: the same runner, store and sort, so the
    people show in the app. Runs apart from the app's engine, so a dev reload can't stop it."""
    from types import SimpleNamespace

    from mediamind.api.routes.scans import build_scan_runner
    from mediamind.config import models_dir
    from mediamind.core.settings import SettingsStore
    from mediamind.providers.manager import ProviderManager

    registry = LibraryRegistry()
    try:
        lib = registry.add(Path(args.folder))
    except NotADirectoryError as exc:
        logger.error("Not a folder: %s", exc)
        return 2
    if folder := folder_choices.ignored_at(lib.root):
        logger.error("%s is ignored; bring it back with: mediamind folder choices FOLDER --restore NAME", folder)
        return 2
    state = SimpleNamespace(registry=registry, settings=SettingsStore(), providers=ProviderManager(models_dir()))
    runner = build_scan_runner(state, lib, "faces")
    if runner is None:
        logger.error("No face model is installed; download one in the app first")
        return 2
    job = Job(id=f"cli-{uuid.uuid4().hex[:8]}", library_id=lib.id, type="faces", state="running", triggered_by="cli")
    logger.info("Job %s started (type=faces, library=%s, by=cli)", job.id, lib.id)
    started = time.monotonic()
    ctx = JobContext(job, threading.Event(), None, None)
    try:
        result = runner(ctx) or {}
    except Exception:
        logger.exception("Job %s failed", job.id)
        return 1
    logger.info("Job %s succeeded in %.1fs: %s", job.id, time.monotonic() - started, result)
    ctx.log_steps()
    if args.watch:
        registry.set_watched(lib.id, True, True)
        logger.info("Watching %s for new pictures and videos, faces included", lib.path)
    _emit({k: result.get(k) for k in ("files", "faces", "people", "no_face_files", "unreadable_files")}
          | {"review": "open this folder in MediaMind and choose Who's who"}, args.json)
    return 0


def cmd_faces_rescan(args) -> int:
    """Who's who, No faces found: scan again, for the files the scan never got through (or `--all`,
    those in which it found nobody too)."""
    from contextlib import closing
    from types import SimpleNamespace

    from mediamind.api.routes.scans import build_rescan_runner
    from mediamind.config import models_dir
    from mediamind.core import placement
    from mediamind.core.settings import SettingsStore
    from mediamind.providers.manager import ProviderManager

    registry = LibraryRegistry()
    lib = registry.find(Path(args.folder).resolve())
    if lib is None:
        logger.error("This folder isn't in MediaMind yet: scan it first")
        return 2
    with closing(open_library_db(lib.root)) as conn:
        files = placement.no_face_files(conn)
    missed = [f["path"] for f in files if not f["scanned"]]
    paths = [f["path"] for f in files] if args.all else missed
    result = {"no_face_files": len(files), "not_scanned": len(missed)}
    if paths and not args.dry_run:
        state = SimpleNamespace(registry=registry, settings=SettingsStore(), providers=ProviderManager(models_dir()))
        runner = build_rescan_runner(state, lib, paths)
        if runner is None:
            logger.error("No face model is installed; download one in the app first")
            return 2
        job = Job(id=f"cli-{uuid.uuid4().hex[:8]}", library_id=lib.id, type="faces", state="running", triggered_by="cli")
        logger.info("Job %s started (type=faces again, %d files, library=%s, by=cli)", job.id, len(paths), lib.id)
        started = time.monotonic()
        result |= runner(JobContext(job, threading.Event(), None, None))
        logger.info("Job %s succeeded in %.1fs: %s", job.id, time.monotonic() - started, result)
    _emit(result, args.json)
    return 0


def _unchanged(root: Path, m: StoredMember) -> bool:
    try:
        st = (root / m.path).stat()
    except OSError:
        return False
    return st.st_size == m.size and same_date(st.st_mtime, m.mtime)


def cmd_apply(args) -> int:
    root = _library_root(args.folder, register=False)
    scan = _load(root) if root else None
    if scan is None:
        logger.error("No duplicate scan for %s; run: mediamind dupes scan", args.folder)
        return 2
    picks: list[StoredMember] = []
    skipped: list[ManifestEntry] = []
    for m, keep, _ in removals(scan, root):
        path, reason = root / m.path, ""
        if not _unchanged(root, keep):
            reason = "the copy being kept changed or is gone since the scan"
        elif not _unchanged(root, m):
            reason = "this file changed or is gone since the scan"
        elif os.path.samefile(root / keep.path, path):
            reason = "same file as the copy being kept, reached by a second path"
        if reason:
            skipped.append(ManifestEntry(str(path), "skipped", "", error=reason))
        else:
            picks.append(m)
    return _quarantine(root, picks, skipped, args, "Apply")


def cmd_groups(args) -> int:
    root = _library_root(args.folder, register=False)
    scan = _load(root) if root else None
    if scan is None:
        logger.error("No duplicate scan for %s; run: mediamind dupes scan", args.folder)
        return 2
    groups = [g for g in scan.groups if sum(m.resolution != "trashed" for m in g.files) >= 2]
    if args.json:
        print(json.dumps([{"group": g.id, "match": g.match, "files": [
            {"path": m.path, "size": m.size, "kind": m.kind, "width": m.width, "height": m.height,
             "suggested_keep": m.suggested_keep, "resolution": m.resolution}
            for m in g.files if m.resolution != "trashed"]} for g in groups]))
    else:
        for g in groups:
            live = [m for m in g.files if m.resolution != "trashed"]
            kinds = "+".join(sorted({m.kind for m in live}))
            print(f"group {g.id}: {g.match}, {len(live)} {kinds} files, {sum(m.size for m in live) / 1024**2:.1f} MB")
    logger.info("Listed %d duplicate groups for %s", len(groups), root)
    return 0


def cmd_delete(args) -> int:
    """Every copy in the chosen groups, keepers too: the terminal's "Delete all"."""
    root = _library_root(args.folder, register=False)
    scan = _load(root) if root else None
    if scan is None:
        logger.error("No duplicate scan for %s; run: mediamind dupes scan", args.folder)
        return 2
    by_id = {g.id: g for g in scan.groups}
    unknown = [gid for gid in args.group if gid not in by_id]
    if unknown:
        logger.error("No such group in the last scan: %s (list them with: mediamind dupes groups)", unknown)
        return 2
    picks: list[StoredMember] = []
    skipped: list[ManifestEntry] = []
    for gid in dict.fromkeys(args.group):
        for m in by_id[gid].files:
            if m.resolution == "trashed":
                continue
            if _unchanged(root, m):
                picks.append(m)
            else:
                skipped.append(ManifestEntry(str(root / m.path), "skipped", "",
                                             error="this file changed or is gone since the scan"))
    return _quarantine(root, picks, skipped, args, "Delete")


def _quarantine(root: Path, picks: list[StoredMember], skipped: list[ManifestEntry], args, label: str) -> int:
    """Move `picks` into this run's quarantine folder (dry run without --yes), write the manifest,
    and mark them removed so the app stops listing them."""
    quarantine = root / LIBRARY_DATA_DIRNAME / "duplicates" / time.strftime("%Y%m%d-%H%M%S")
    ops = [FileOp(root / m.path, quarantine / Path(m.path).parent) for m in picks]
    member_of = {str(root / m.path): m.id for m in picks}
    summary = {"to_move": len(ops), "space": _gb(sum(m.size for m in picks)), "skipped_changed": len(skipped)}
    logger.info("%s plan for %s: %s", label, root, summary)
    if not args.yes:
        summary["dry_run"] = "nothing changed; add --yes to move these into quarantine"
        _emit(summary, args.json)
        return 0

    report = execute(ops, on_progress=_progress_logger("moving"))
    manifest = quarantine / "manifest.csv"
    _write_manifest(manifest, report.entries + skipped)
    moved = [e.source for e in report.entries if e.action == "moved"]
    conn = open_library_db(root)
    try:
        mark_members_trashed(conn, [member_of[s] for s in moved])
    finally:
        conn.close()
    for e in report.errors:
        logger.error("Could not move %s: %s", e.source, e.error)
    summary.update({
        "moved": len(moved),
        "errors": len(report.errors),
        "count_check": "ok" if len(moved) + len(report.errors) == len(ops) else "MISMATCH",
        "quarantine": str(quarantine),
        "manifest": str(manifest),
        "undo": f'mediamind dupes undo "{manifest}" --yes',
    })
    _emit(summary, args.json)
    return 0 if report.ok else 1


def cmd_undo(args) -> int:
    manifest = Path(args.manifest)
    try:
        with open(manifest, encoding="utf-8", newline="") as fh:
            rows = [r for r in csv.DictReader(fh) if r["action"] == "moved"]
    except (OSError, KeyError) as exc:
        logger.error("Cannot read manifest %s: %s", manifest, exc)
        return 2
    # A manifest is a file anyone can write: restore only from its own quarantine folder, and only
    # to a place inside the folder that quarantine belongs to.
    run_dir = manifest.resolve().parent
    root = run_dir.parent.parent.parent
    if run_dir.parent.name != "duplicates" or run_dir.parent.parent.name != LIBRARY_DATA_DIRNAME:
        logger.error("Not a duplicates quarantine manifest: %s", manifest)
        return 2
    safe = [r for r in rows if within(run_dir, r["destination"]) and within(root, r["source"])]
    for r in rows:
        if r not in safe:
            logger.error("Refused a manifest row that leaves the folder: %s", r["source"])
    ops = [FileOp(Path(r["destination"]), Path(r["source"]).parent) for r in safe if Path(r["destination"]).exists()]
    summary = {"to_restore": len(ops), "already_gone_from_quarantine": len(safe) - len(ops),
               "refused": len(rows) - len(safe)}
    if not args.yes:
        summary["dry_run"] = "nothing changed; add --yes to restore"
        _emit(summary, args.json)
        return 0
    report = execute(ops, manifest_path=manifest.with_name("undo-manifest.csv"), on_progress=_progress_logger("restoring"))
    for e in report.errors:
        logger.error("Could not restore %s: %s", e.source, e.error)
    summary.update({"restored": report.handled, "errors": len(report.errors),
                    "next": "run dupes scan again so the app lists them"})
    _emit(summary, args.json)
    return 0 if report.ok else 1


def cmd_collage(args) -> int:
    from mediamind.core import collage, video_collage

    spec = collage.Spec(args.layout, args.columns, args.border, args.background, not args.whole)
    paths = [Path(p).resolve() for p in args.files]
    moving = any(video_collage.is_moving(p) for p in paths)
    try:
        target = video_collage.save(paths, spec)["path"] if moving else collage.save(paths, spec)
    except collage.CollageError as exc:
        logger.error("No collage: %s", exc)
        return 2
    _emit({"saved": str(target), "videos" if moving else "pictures": len(paths), "layout": args.layout}, args.json)
    return 0


_PIPES = "\\\\.\\pipe\\"
_APP_PIPE_PREFIX = "MediaMind.Automation."


def app_request(request: dict, app: str | None = None) -> dict:
    """One command to a running MediaMind window over its automation pipe (see the app's
    Services/MediaMind/MediaMindAutomation.cs). It never takes focus or moves the window."""
    names = sorted(n for n in os.listdir(_PIPES) if n.startswith(_APP_PIPE_PREFIX))
    if app:
        names = [n for n in names if n[len(_APP_PIPE_PREFIX):].lower() == app.lower()]
    if not names:
        raise RuntimeError("no MediaMind window is running" + (f" for {app}" if app else ""))
    with open(_PIPES + names[0], "r+b", buffering=0) as pipe:
        from mediamind.core.pipe_owner import served_by_this_user

        if not served_by_this_user(pipe.fileno()):
            raise RuntimeError("that window belongs to another account; nothing was sent")
        pipe.write((json.dumps(request) + "\n").encode("utf-8"))
        reply = b""
        while not reply.endswith(b"\n"):
            chunk = pipe.read(1 << 16)
            if not chunk:
                break
            reply += chunk
    return json.loads(reply.decode("utf-8"))


_PAGES = {"duplicates": "duplicates:::{}", "whos-who": "teach::{}"}
# A registered folder opens as its library; the forms above are the "not scanned yet" pages.
_LIBRARY_PAGES = {"duplicates": "duplicates:{}::", "whos-who": "teach:{}:"}


def _page_address(page: str, folder: str) -> str:
    path = Path(folder).resolve()
    lib = LibraryRegistry().find(path)
    return _LIBRARY_PAGES[page].format(lib.id) if lib else _PAGES[page].format(str(path))


def cmd_app(args) -> int:
    request: dict = {"command": args.cmd}
    if args.cmd == "open":
        request["path"] = _page_address(args.page, args.path) if args.page else args.path
    elif args.cmd in ("select", "close"):
        request["tab"] = args.tab
    elif args.cmd == "find":
        request["text"] = args.text or ""
    elif args.cmd in ("invoke", "click", "set"):
        request["target"] = args.target
        if args.cmd == "set":
            request["value"] = args.value
    elif args.cmd == "shot":
        request["out"] = str(Path(args.out).resolve())
    try:
        reply = app_request(request, args.app)
    except (OSError, RuntimeError) as exc:
        logger.error("app %s: %s", args.cmd, exc)
        return 2
    logger.info("app %s -> %s", args.cmd, "ok" if reply.get("ok") else reply.get("error"))
    print(json.dumps(reply, indent=None if args.json else 2))
    return 0 if reply.get("ok") else 1


def _progress_logger(label: str):
    last = [0.0]

    def report(done: int, total: int) -> None:
        if time.monotonic() - last[0] >= 10 or done == total:
            last[0] = time.monotonic()
            logger.info("%s %d/%d", label, done, total)

    return report


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mediamind", description="MediaMind on the command line.")
    sub = p.add_subparsers(dest="area", required=True)
    dupes = sub.add_parser("dupes", help="find and remove exact duplicate media").add_subparsers(dest="cmd", required=True)

    s = dupes.add_parser("scan", help="find duplicates (read-only); results show in the app's Duplicates page")
    s.add_argument("folder")
    s.set_defaults(func=cmd_scan)

    a = dupes.add_parser("apply", help="move the last scan's exact copies into quarantine (dry run without --yes)")
    a.add_argument("folder")
    a.add_argument("--yes", action="store_true", help="really move the files")
    a.set_defaults(func=cmd_apply)

    g = dupes.add_parser("groups", help="list the last scan's groups with their numbers (--json adds every file)")
    g.add_argument("folder")
    g.set_defaults(func=cmd_groups)

    d = dupes.add_parser("delete", help="move EVERY copy in the given groups into quarantine, keepers too "
                                        "(dry run without --yes)")
    d.add_argument("folder")
    d.add_argument("--group", type=int, action="append", required=True, help="a group number; repeat for more")
    d.add_argument("--yes", action="store_true", help="really move the files")
    d.set_defaults(func=cmd_delete)

    u = dupes.add_parser("undo", help="restore files an apply or delete moved (dry run without --yes)")
    u.add_argument("manifest")
    u.add_argument("--yes", action="store_true", help="really restore the files")
    u.set_defaults(func=cmd_undo)

    faces = sub.add_parser("faces", help="find the people in your media").add_subparsers(dest="cmd", required=True)
    fs = faces.add_parser("scan", help="Scan for People (read-only); results show in the app's Who's who")
    fs.add_argument("folder")
    fs.add_argument("--watch", action="store_true", help="then watch the folder, faces included")
    fs.add_argument("--json", action="store_true")
    fs.set_defaults(func=cmd_faces_scan)
    again = faces.add_parser("rescan", help="look for faces again in files the scan never got through")
    again.add_argument("folder")
    again.add_argument("--all", action="store_true", help="also in files where it found nobody")
    again.add_argument("--dry-run", action="store_true", help="only count them")
    again.add_argument("--json", action="store_true")
    again.set_defaults(func=cmd_faces_rescan)
    from mediamind.cli_inbox import add_parsers as add_inbox_parsers

    inbox_cmds = add_inbox_parsers(sub, faces)
    from mediamind.cli_pick import add_parsers as add_pick_parsers

    inbox_cmds += add_pick_parsers(faces)
    from mediamind.cli_people import add_parsers as add_people_parsers

    inbox_cmds += add_people_parsers(sub)
    from mediamind.cli_index import add_parsers as add_index_parsers

    add_index_parsers(sub)

    studio = sub.add_parser("studio", help="make new pictures from existing ones").add_subparsers(dest="cmd", required=True)
    c = studio.add_parser("collage", help="put pictures or videos side by side (or stacked, or in a grid) and save "
                                          "the result as the next free collage_NNN.jpg (.mp4) next to the first one")
    c.add_argument("files", nargs="+", help="pictures, or videos, in order")
    c.add_argument("--layout", choices=("row", "column", "grid"), default="row")
    c.add_argument("--columns", type=int, default=0, help="grid only; 0 = as square as possible")
    c.add_argument("--border", type=float, default=0.0, help="space around and between pictures, in percent")
    c.add_argument("--background", default="#FFFFFF", help="border colour, e.g. #000000")
    c.add_argument("--whole", action="store_true", help="grid only: show whole pictures instead of filling each cell")
    c.set_defaults(func=cmd_collage)

    app = sub.add_parser("app", help="drive a running MediaMind window without touching the screen").add_subparsers(
        dest="cmd", required=True)
    app_cmds = [
        app.add_parser("tabs", help="list the open tabs"),
        app.add_parser("open", help="open a folder (or a MediaMind page address) in a new tab"),
        app.add_parser("select", help="show tab N"),
        app.add_parser("close", help="close tab N"),
        app.add_parser("find", help="list the controls and text on screen (optionally only those containing TEXT)"),
        app.add_parser("invoke", help="press a control (a button, tick box, tab, list item) by its id or label, or run a menu command on what is selected: command:IgnoreFolder"),
        app.add_parser("set", help="set a slider or text box"),
        app.add_parser("shot", help="save a picture of the window as the app draws it (works behind other windows)"),
        app.add_parser("click", help="open a tile in a grid, as a click on it would (invoke only selects it)"),
    ]
    app_cmds[1].add_argument("path")
    app_cmds[1].add_argument("--page", choices=sorted(_PAGES), help="open this page for the folder instead of its files")
    for cmd_parser in app_cmds[2:4]:
        cmd_parser.add_argument("tab", type=int)
    app_cmds[4].add_argument("text", nargs="?")
    app_cmds[5].add_argument("target")
    app_cmds[6].add_argument("target")
    app_cmds[6].add_argument("value")
    app_cmds[7].add_argument("out")
    app_cmds[8].add_argument("target")
    for cmd_parser in app_cmds:
        cmd_parser.add_argument("--app", help="which MediaMind when more than one runs, e.g. FilesDev or MediaMindStable")
        cmd_parser.set_defaults(func=cmd_app)

    for sp in (s, a, g, d, u, c, *app_cmds, *inbox_cmds):
        sp.add_argument("--json", action="store_true", help="print the summary as one JSON object")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not logging.getLogger().handlers:
        configure_logging(filename="cli.log")
    logger.info("mediamind %s (log: %s)", " ".join(sys.argv[1:] if argv is None else argv), logs_dir() / "cli.log")
    kept_answers.drop()  # what the command changes, the app's next start must not show as it was
    try:
        return args.func(args)
    except Exception:
        logger.exception("Command failed")
        return 1
    finally:
        kept_answers.drop()


if __name__ == "__main__":
    sys.exit(main())
