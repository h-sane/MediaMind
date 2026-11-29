"""MediaMind on the command line, for people and for AI agents.

    mediamind dupes scan  <folder> --plan plan.json   read-only: find duplicates, write a plan
    mediamind dupes apply plan.json [--yes]           move exact copies into quarantine
    mediamind dupes undo  <manifest.csv> [--yes]      put quarantined files back

Every command prints a short summary (counts and sizes, no file names) and
`--json` prints it as one JSON object instead. Progress goes to stderr.
Exit codes: 0 done, 1 finished with errors, 2 bad input.

Only byte-identical copies are ever removed, and "removed" means moved into
`<folder>/.mediamind/duplicates/<stamp>/` on the same drive: instant, out of
every later scan, and undoable. Look-alike pictures (near duplicates) are
listed in the plan for review and never touched. The Recycle Bin is not used
because Windows silently deletes files too big for it.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
from pathlib import Path

from mediamind.config import LIBRARY_DATA_DIRNAME
from mediamind.core.dedupe import DuplicateGroup, find_duplicates, keeper_key
from mediamind.core.safety import FileOp, ManifestEntry, _write_manifest, execute
from mediamind.core.scanner import scan_folder

PLAN_VERSION = 1


def _progress(label: str):
    last = [0.0]

    def report(done: int, total: int | None = None) -> None:
        now = time.monotonic()
        if now - last[0] < 1 and done != total:
            return
        last[0] = now
        text = f"{done:,}/{total:,}" if total else f"{done:,}"
        print(f"\r{label}: {text}   ", end="", file=sys.stderr, flush=True)

    return report


def _gb(n: int) -> str:
    return f"{n / 1024**3:.2f} GB"


def _emit(summary: dict, as_json: bool) -> None:
    print(file=sys.stderr)
    if as_json:
        print(json.dumps(summary))
    else:
        for k, v in summary.items():
            print(f"{k}: {v}")


def plan_groups(groups: list[DuplicateGroup]) -> list[dict]:
    """Plan rows per group. Within a group, files with the same content hash are
    byte-identical: the best of them stays and the rest are marked for removal.
    Files that only look alike are never marked."""
    out = []
    for g in groups:
        remove_of: dict[Path, Path] = {}
        by_hash: dict[str, list] = {}
        for f in g.files:
            if not f.content_hash.startswith("\x00"):
                by_hash.setdefault(f.content_hash, []).append(f)
        for same in by_hash.values():
            keep = max(same, key=keeper_key)
            for f in same:
                if f is not keep:
                    remove_of[f.path] = keep.path
        out.append({
            "match": g.match,
            "files": [
                {
                    "path": str(f.path), "size": f.size, "mtime": f.mtime,
                    "keeper": f.is_best,
                    "remove_as_copy_of": str(remove_of[f.path]) if f.path in remove_of else None,
                }
                for f in g.files
            ],
        })
    return out


def cmd_scan(args) -> int:
    root = Path(args.folder).resolve()
    if not root.is_dir():
        print(f"not a folder: {root}", file=sys.stderr)
        return 2
    files = list(scan_folder(root, on_walk=_progress("listing"), on_stat=_progress("reading sizes")))
    print(file=sys.stderr)
    groups = find_duplicates(files, progress=_progress("fingerprinting"))
    rows = plan_groups(groups)
    removable = [f for g in rows for f in g["files"] if f["remove_as_copy_of"]]
    summary = {
        "folder_files": len(files),
        "media_files": sum(1 for f in files if f.is_media),
        "duplicate_groups": len(rows),
        "exact_copies_to_remove": len(removable),
        "space_freed": _gb(sum(f["size"] for f in removable)),
        "lookalike_groups_to_review": sum(1 for g in rows if g["match"] == "near"),
        "plan": str(Path(args.plan).resolve()),
    }
    plan = {"version": PLAN_VERSION, "root": str(root), "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            "summary": summary, "groups": rows}
    Path(args.plan).write_text(json.dumps(plan, indent=1), encoding="utf-8")
    _emit(summary, args.json)
    return 0


def _unchanged(path: str, size: int, mtime: float) -> bool:
    try:
        st = Path(path).stat()
    except OSError:
        return False
    return st.st_size == size and st.st_mtime == mtime


def cmd_apply(args) -> int:
    try:
        plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
        assert plan["version"] == PLAN_VERSION
    except (OSError, ValueError, KeyError, AssertionError):
        print(f"not a MediaMind duplicate plan: {args.plan}", file=sys.stderr)
        return 2
    root = Path(plan["root"])
    quarantine = root / LIBRARY_DATA_DIRNAME / "duplicates" / time.strftime("%Y%m%d-%H%M%S")

    ops: list[FileOp] = []
    skipped: list[ManifestEntry] = []
    size_of: dict[str, int] = {}
    for g in plan["groups"]:
        info = {f["path"]: f for f in g["files"]}
        for f in g["files"]:
            if not f["remove_as_copy_of"]:
                continue
            keep = info[f["remove_as_copy_of"]]
            reason = ""
            if not _unchanged(keep["path"], keep["size"], keep["mtime"]):
                reason = "the copy being kept changed or is gone since the scan"
            elif not _unchanged(f["path"], f["size"], f["mtime"]):
                reason = "this file changed or is gone since the scan"
            elif os.path.samefile(keep["path"], f["path"]):
                reason = "same file as the copy being kept, reached by a second path"
            elif not Path(f["path"]).is_relative_to(root):
                reason = "outside the scanned folder"
            if reason:
                skipped.append(ManifestEntry(f["path"], "skipped", "", error=reason))
                continue
            rel_parent = Path(f["path"]).parent.relative_to(root)
            ops.append(FileOp(Path(f["path"]), quarantine / rel_parent))
            size_of[f["path"]] = f["size"]

    summary = {"to_move": len(ops), "space": _gb(sum(size_of.values())), "skipped_changed": len(skipped)}
    if not args.yes:
        summary["dry_run"] = "nothing changed; add --yes to move these into quarantine"
        _emit(summary, args.json)
        return 0

    report = execute(ops, on_progress=_progress("moving"))
    manifest = quarantine / "manifest.csv"
    _write_manifest(manifest, report.entries + skipped)
    moved = sum(1 for e in report.entries if e.action == "moved")
    summary.update({
        "moved": moved,
        "errors": len(report.errors),
        "count_check": "ok" if moved + len(report.errors) == len(ops) else "MISMATCH",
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
        print(f"cannot read manifest: {exc}", file=sys.stderr)
        return 2
    ops = [FileOp(Path(r["destination"]), Path(r["source"]).parent) for r in rows if Path(r["destination"]).exists()]
    summary = {"to_restore": len(ops), "already_gone_from_quarantine": len(rows) - len(ops)}
    if not args.yes:
        summary["dry_run"] = "nothing changed; add --yes to restore"
        _emit(summary, args.json)
        return 0
    report = execute(ops, manifest_path=manifest.with_name("undo-manifest.csv"), on_progress=_progress("restoring"))
    summary.update({"restored": report.handled, "errors": len(report.errors)})
    _emit(summary, args.json)
    return 0 if report.ok else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mediamind", description="MediaMind on the command line.")
    sub = p.add_subparsers(dest="area", required=True)
    dupes = sub.add_parser("dupes", help="find and remove exact duplicate media").add_subparsers(dest="cmd", required=True)

    s = dupes.add_parser("scan", help="read-only: find duplicates and write a plan file")
    s.add_argument("folder")
    s.add_argument("--plan", required=True, help="where to write the plan (JSON)")
    s.set_defaults(func=cmd_scan)

    a = dupes.add_parser("apply", help="move the plan's exact copies into quarantine (dry run without --yes)")
    a.add_argument("plan")
    a.add_argument("--yes", action="store_true", help="really move the files")
    a.set_defaults(func=cmd_apply)

    u = dupes.add_parser("undo", help="restore files an apply moved (dry run without --yes)")
    u.add_argument("manifest")
    u.add_argument("--yes", action="store_true", help="really restore the files")
    u.set_defaults(func=cmd_undo)

    for sp in (s, a, u):
        sp.add_argument("--json", action="store_true", help="print the summary as one JSON object")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
