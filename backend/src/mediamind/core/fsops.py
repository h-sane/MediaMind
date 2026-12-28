"""Explorer-style file operations (new folder / rename / move / copy / delete)
for the whole-filesystem browsing shell (`api/routes/fs_ops.py`).

Builds on `core/safety.py`'s V0-ported engine rather than reinventing it —
`ExecutionReport`/`ManifestEntry`/`FileOp`/`execute`/`trash` already give
copy-then-delete semantics, per-file resilience, and manifest writing at file
granularity. This module adds the entry-level orchestration and directory-tree
support real Explorer interactions need: same-volume atomic moves, resilient
recursive tree copy/move, Explorer-style collision naming, and (with
`core/oplog.py`) a bounded undo/redo log.

Safety-rule mapping (see CLAUDE.md):
- Same-volume move -> atomic `os.replace` (cannot leave a half-state on
  crash — a *stronger* guarantee than copy-then-delete for this case).
- Cross-volume move, or a directory move that must be recreated on another
  volume -> copy-then-delete: the source is only removed after every byte of
  the copy has succeeded.
- Rename is non-destructive (nothing is lost, trivially reversible) and is
  exempt from the manifest/count-check machinery; it still gets an op-log
  line so `undo`/`redo` can reverse/replay it.
- Every batch operation writes a manifest and never aborts on a single bad
  file — a failure becomes an `error` entry and the rest of the batch
  continues.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import stat
import sys
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from mediamind.config import fs_ops_dir
from mediamind.core import departed
from mediamind.core.oplog import append_op_log
from mediamind.core.safety import (
    copy_durably,
    is_junction,
    recycle_bin_supported,
    ExecutionReport,
    ManifestEntry,
    _flush_manifest,
    _write_manifest,
    new_manifest_path,
)

_ILLEGAL_NAME_CHARS = re.compile(r'[<>:"/\\|?*]')
_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

logger = logging.getLogger(__name__)


class FsOpError(ValueError):
    """A validation failure that should become an HTTP 4xx, not a manifest entry."""


class FsNameCollisionError(FsOpError):
    """A rename/new-folder target name already exists — the route maps this
    to 409 so the frontend keeps the rename editor open, distinct from a
    generic 422 validation failure."""


class FsCopyTreeError(FsOpError):
    """A directory copy (`_copy_tree_resilient`) had per-file failures. Carries
    the granular per-file `ManifestEntry` list so the caller can surface each
    one, on top of this summary exception."""

    def __init__(self, message: str, errors: list[ManifestEntry]):
        super().__init__(message)
        self.errors = errors


# ---------------------------------------------------------------------------
# Name validation / collision naming
# ---------------------------------------------------------------------------

def validate_leaf_name(name: str) -> str:
    """Validate a proposed file/folder name (Windows-first rules). Raises
    FsOpError with a user-facing message if invalid; returns the name unchanged
    otherwise (no silent mutation — callers see exactly what will land on disk)."""
    stripped = name.strip()
    if not stripped:
        raise FsOpError("Name cannot be empty")
    if _ILLEGAL_NAME_CHARS.search(stripped):
        raise FsOpError('Name cannot contain: < > : " / \\ | ? *')
    if stripped != name or name.endswith(" ") or name.endswith("."):
        raise FsOpError("Name cannot end with a space or a period")
    if stripped.split(".")[0].upper() in _RESERVED_NAMES:
        raise FsOpError(f'"{stripped}" is a reserved name')
    return stripped


def explorer_unique_destination(folder: Path, src: Path, same_folder: bool) -> Path:
    """Explorer-style collision-safe destination for `src` inside `folder`.

    Pasting into the *same* folder it came from (a copy of an item beside
    itself) uses Explorer's "name - Copy" / "name - Copy (2)" convention;
    pasting into a different folder that already has a same-named entry uses
    "name (2)" / "name (3)" instead. Directories collide the same way as
    files (no extension to preserve).
    """
    dest = folder / src.name
    if not dest.exists():
        return dest
    stem, suffix = src.stem, src.suffix
    n = 1
    while True:
        if same_folder:
            candidate_name = f"{stem} - Copy{suffix}" if n == 1 else f"{stem} - Copy ({n}){suffix}"
        else:
            candidate_name = f"{stem} ({n + 1}){suffix}"
        candidate = folder / candidate_name
        if not candidate.exists():
            return candidate
        n += 1


def _same_volume(a: Path, b: Path) -> bool:
    try:
        return os.stat(a).st_dev == os.stat(b).st_dev
    except OSError:
        return False


# ---------------------------------------------------------------------------
# New folder
# ---------------------------------------------------------------------------

def new_folder(parent: Path, name: str | None) -> Path:
    if name is None:
        base_name = "New folder"
    else:
        base_name = validate_leaf_name(name)

    dest = parent / base_name
    n = 2
    while dest.exists():
        dest = parent / f"{base_name} ({n})"
        n += 1
    dest.mkdir(parents=False, exist_ok=False)
    append_op_log({"kind": "new_folder", "path": str(dest)})
    return dest


# ---------------------------------------------------------------------------
# Rename
# ---------------------------------------------------------------------------

def rename(path: Path, new_name: str) -> Path:
    """Rename `path` in place. Callers must reject symlinks *before* resolving
    to this real path — `resolve_os_path` already follows a symlink to its
    real target, so an `os.path.islink` check here would never fire."""
    validated = validate_leaf_name(new_name)
    dest = path.parent / validated
    # On Windows a change of capitals only finds the file itself at the new name.
    if dest.exists() and not (validated.lower() == path.name.lower() and os.path.samefile(path, dest)):
        raise FsNameCollisionError(f'"{validated}" already exists here')
    os.rename(path, dest)
    departed.moved(path, dest)
    append_op_log({"kind": "rename", "old_path": str(path), "new_path": str(dest)})
    return dest


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------

# A picture the app was just showing, or the engine was reading, is let go of within moments.
_IN_USE_WAITS = (0.05, 0.1, 0.2, 0.4, 0.8, 1.5)
_IN_USE = 32  # ERROR_SHARING_VIOLATION


def _remove_file(path: Path) -> None:
    for wait in (*_IN_USE_WAITS, None):
        try:
            return os.remove(path)
        except PermissionError as exc:
            if wait is None or getattr(exc, "winerror", None) != _IN_USE:
                raise
            time.sleep(wait)


def _delete_for_good(path: Path) -> None:
    """Removed first, asked about only when that fails: a vault takes 0.2 s for every question and
    seconds for the first one about a file (measured 2026-12-28)."""
    try:
        return _remove_file(path)
    except FileNotFoundError:
        raise FileNotFoundError("No longer exists") from None
    except (PermissionError, IsADirectoryError) as exc:  # a folder, or marked read-only
        if getattr(exc, "winerror", None) == _IN_USE:
            raise
    mode = os.lstat(path).st_mode
    if stat.S_ISLNK(mode) or is_junction(path):
        raise FsOpError("Links to other folders are not supported")
    if stat.S_ISDIR(mode):
        return shutil.rmtree(path)
    os.chmod(path, stat.S_IWRITE)  # read-only does not keep a file from being deleted, as in Explorer
    _remove_file(path)


def _delete_one(path: Path, permanent: bool, dry_run: bool) -> ManifestEntry:
    action = "deleted" if permanent else "trashed"
    try:
        if permanent and not dry_run:
            _delete_for_good(path)
        else:
            if not path.exists() and not os.path.islink(path):
                raise FileNotFoundError("No longer exists")
            if not permanent and not recycle_bin_supported(path):
                raise FsOpError("This drive has no Recycle Bin, so nothing was deleted")
            if dry_run:
                return ManifestEntry(str(path), f"dry-run-{action}", "", "")
            from send2trash import send2trash

            send2trash(str(path))
        departed.note(path)
        return ManifestEntry(str(path), action, "", "")
    except Exception as exc:  # a bad item never aborts the rest of the batch
        logger.warning("could not delete a file: %s", exc)
        if getattr(exc, "winerror", None) == _IN_USE:
            return ManifestEntry(str(path), "error", "", "another program is using it. Close it there and try again.")
        return ManifestEntry(str(path), "error", "", getattr(exc, "strerror", None) or str(exc))


def delete_entries(paths: list[Path], permanent: bool, dry_run: bool = False) -> ExecutionReport:
    report = ExecutionReport(planned=len(paths))
    start = time.perf_counter()
    if permanent and len(paths) > 1:  # each one is a wait for the drive, and a vault takes several at a time
        with ThreadPoolExecutor(4) as pool:
            report.entries = list(pool.map(lambda p: _delete_one(p, permanent, dry_run), paths))
    else:
        report.entries = [_delete_one(p, permanent, dry_run) for p in paths]
    report.errors = [e for e in report.entries if e.action == "error"]
    report.handled = len(report.entries) - len(report.errors)
    deleted = [] if dry_run else [{"path": e.source, "permanent": permanent} for e in report.entries if e.action != "error"]
    logger.info("%d of %d file(s) deleted in %.0f ms", len(deleted), len(paths), (time.perf_counter() - start) * 1000)

    manifest_path = new_manifest_path(fs_ops_dir(), "delete")
    _write_manifest(manifest_path, report.entries)
    report.manifest_path = manifest_path
    if deleted:
        from mediamind.core.copies import forget_listings

        forget_listings(d["path"] for d in deleted)
        # Logged for the "Recent deletions" history panel (Phase P item 4)
        # only — `core/oplog.py::undo_last` deliberately has no case for
        # kind "delete" beyond a friendly "can't be undone here" message.
        # Permanent deletes are genuinely gone (nothing to reverse); trashed
        # items went to the real OS Recycle Bin, and restoring from there
        # programmatically by path is the kind of fragile, hard-to-verify
        # shell automation this project's safety rules steer away from — the
        # panel instead hands the user off to the real, trusted Recycle Bin
        # UI to restore (see `api/routes/fs_ops.py`'s recent-deletions route).
        append_op_log({"kind": "delete", "manifest_path": str(manifest_path), "deletes": deleted})
    return report


# ---------------------------------------------------------------------------
# Move / copy
# ---------------------------------------------------------------------------

def _copy_tree_resilient(src_dir: Path, dst_dir: Path) -> tuple[list[Path], list[ManifestEntry]]:
    """Recursively copy a directory, never aborting on one bad file. Returns
    (source files copied, error entries) — the caller decides what to do with the
    source based on whether any errors occurred."""
    copied: list[Path] = []
    errors: list[ManifestEntry] = []
    for root, dirs, files in os.walk(src_dir):
        rel = Path(root).relative_to(src_dir)
        target_root = dst_dir / rel
        try:
            target_root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            errors.append(ManifestEntry(str(Path(root)), "error", "", str(exc)))
            dirs[:] = []  # can't descend further under an uncreated target
            continue
        for name in files:
            src_file = Path(root) / name
            dst_file = target_root / name
            try:
                copy_durably(src_file, dst_file)
                copied.append(src_file)
            except OSError as exc:
                errors.append(ManifestEntry(str(src_file), "error", "", str(exc)))
    return copied, errors


def _reject_if_dest_inside_source(source: Path, dest: Path) -> str | None:
    if dest == source:
        return "Source and destination are the same"
    if source in dest.parents:
        return "Cannot move or copy a folder into itself"
    return None


def _move_tree_across_volumes(source: Path, target: Path) -> None:
    """Delete only what was copied, then only folders left empty: a file that arrives while the
    copy runs stays where it is. A junction is refused, as deleting through it would remove files
    that live somewhere else."""
    if is_junction(source) or any(is_junction(Path(r) / d) for r, dirs, _ in os.walk(source) for d in dirs):
        raise FsOpError("This folder contains a folder shortcut (junction). Move it separately.")
    copied, errors = _copy_tree_resilient(source, target)
    if errors:
        raise FsCopyTreeError(f"{len(errors)} file(s) failed to copy — original left in place", errors)
    for path in copied:
        path.unlink()
    for root, _, _ in os.walk(source, topdown=False):
        try:
            os.rmdir(root)
        except OSError:
            logger.warning("move: kept a folder that still holds files that arrived during the move")


def move_one(source: Path, dest_folder: Path) -> Path:
    """Physically move `source` into `dest_folder`, using the same
    same-volume-atomic / cross-volume-copy-then-delete rule the public
    `move_entries()` batch loop uses. No manifest/oplog bookkeeping — shared
    by that loop and by `core/oplog.py`'s undo/redo, which only need the raw
    operation."""
    if not source.exists():
        raise FileNotFoundError("No longer exists")
    reject_reason = _reject_if_dest_inside_source(source, dest_folder)
    if reject_reason:
        raise FsOpError(reject_reason)

    target = explorer_unique_destination(dest_folder, source, same_folder=False)
    if _same_volume(source, dest_folder):
        # Windows rename refuses an existing target; replace would overwrite a file that
        # appeared there after the free name was picked.
        (os.rename if sys.platform == "win32" else os.replace)(str(source), str(target))
    elif source.is_dir() and not os.path.islink(source):
        _move_tree_across_volumes(source, target)
    else:
        copy_durably(source, target)
        source.unlink()
    departed.moved(source, target)
    return target


def copy_one(source: Path, dest_folder: Path) -> Path:
    """Physically copy `source` into `dest_folder` — the same-folder-vs-
    different-folder collision-naming rule `copy_entries()` uses, factored out
    so undo/redo's copy-redo path shares it exactly."""
    if not source.exists():
        raise FileNotFoundError("No longer exists")
    reject_reason = _reject_if_dest_inside_source(source, dest_folder)
    if reject_reason:
        raise FsOpError(reject_reason)

    same_folder = source.parent.resolve() == dest_folder.resolve()
    target = explorer_unique_destination(dest_folder, source, same_folder)
    if source.is_dir() and not os.path.islink(source):
        copied, errors = _copy_tree_resilient(source, target)
        if errors:
            raise FsCopyTreeError(f"{len(errors)} file(s) failed to copy", errors)
    else:
        copy_durably(source, target)
    return target


def move_entries(sources: list[Path], dest: Path, dry_run: bool = False) -> ExecutionReport:
    """Move each source into `dest` (see `move_one` for the per-item rule)."""
    report = ExecutionReport(planned=len(sources))
    op_entries: list[dict] = []
    manifest_path = new_manifest_path(fs_ops_dir(), "move")
    written = _flush_manifest(manifest_path, report.entries, 0)

    for source in sources:
        written = _flush_manifest(manifest_path, report.entries, written)
        try:
            if not source.exists():
                raise FileNotFoundError("No longer exists")
            if dest == source.parent:
                report.entries.append(ManifestEntry(str(source), "unchanged", str(source), ""))
                report.handled += 1
                continue

            if dry_run:
                reject_reason = _reject_if_dest_inside_source(source, dest)
                if reject_reason:
                    raise FsOpError(reject_reason)
                target = explorer_unique_destination(dest, source, same_folder=False)
                report.entries.append(ManifestEntry(str(source), "dry-run-moved", str(target), ""))
                report.handled += 1
                continue

            target = move_one(source, dest)
            report.entries.append(ManifestEntry(str(source), "moved", str(target), ""))
            op_entries.append({"original_parent": str(source.parent), "original_path": str(source),
                               "destination": str(target)})
            report.handled += 1
        except Exception as exc:
            if isinstance(exc, FsCopyTreeError):
                for e in exc.errors:
                    report.entries.append(e)
                    report.errors.append(e)
            entry = ManifestEntry(str(source), "error", "", str(exc))
            report.entries.append(entry)
            report.errors.append(entry)

    _flush_manifest(manifest_path, report.entries, written)
    report.manifest_path = manifest_path
    if op_entries and not dry_run:
        append_op_log({"kind": "move", "manifest_path": str(manifest_path), "moves": op_entries})
    return report


def copy_entries(sources: list[Path], dest: Path, dry_run: bool = False) -> ExecutionReport:
    """Copy each source into `dest` (see `copy_one` for the per-item rule)."""
    report = ExecutionReport(planned=len(sources))
    copy_pairs: list[tuple[str, str]] = []

    for source in sources:
        try:
            if not source.exists():
                raise FileNotFoundError("No longer exists")

            if dry_run:
                reject_reason = _reject_if_dest_inside_source(source, dest)
                if reject_reason:
                    raise FsOpError(reject_reason)
                same_folder = source.parent.resolve() == dest.resolve()
                target = explorer_unique_destination(dest, source, same_folder)
                report.entries.append(ManifestEntry(str(source), "dry-run-copied", str(target), ""))
                report.handled += 1
                continue

            target = copy_one(source, dest)
            report.entries.append(ManifestEntry(str(source), "copied", str(target), ""))
            copy_pairs.append((str(source), str(target)))
            report.handled += 1
        except Exception as exc:
            if isinstance(exc, FsCopyTreeError):
                for e in exc.errors:
                    report.entries.append(e)
                    report.errors.append(e)
            entry = ManifestEntry(str(source), "error", "", str(exc))
            report.entries.append(entry)
            report.errors.append(entry)

    manifest_path = new_manifest_path(fs_ops_dir(), "copy")
    _write_manifest(manifest_path, report.entries)
    report.manifest_path = manifest_path
    if copy_pairs and not dry_run:
        append_op_log(
            {
                "kind": "copy",
                "manifest_path": str(manifest_path),
                "copies": [d for _, d in copy_pairs],
                "sources": [s for s, _ in copy_pairs],
            }
        )
    return report


# ---------------------------------------------------------------------------
# Create shortcut (Windows only — Linux and macOS are not covered)
# ---------------------------------------------------------------------------

def _ps_quote(value: str) -> str:
    """Escape a string for embedding in a single-quoted PowerShell literal.
    Single-quoted PowerShell strings never interpolate `$`/backtick (unlike
    double-quoted ones), so the only escaping needed is doubling an embedded
    `'` — this is what keeps a filename containing `$` or `` ` `` from being
    misinterpreted as PowerShell syntax."""
    # PowerShell also ends a single-quoted string at the typographic quotes U+2018 to U+201B.
    for quote in "'‘’‚‛":
        value = value.replace(quote, quote * 2)
    return "'" + value + "'"


def create_shortcut(target: Path, dest_folder: Path, name: str | None = None) -> Path:
    """Create a Windows `.lnk` shortcut to `target` inside `dest_folder`, via
    the same WScript.Shell COM object Explorer's own "Create shortcut" uses
    (invoked through PowerShell rather than adding a pywin32 dependency)."""
    if os.name != "nt":
        raise FsOpError("Shortcuts are only supported on Windows")

    base_name = validate_leaf_name(name) if name else f"{target.stem or target.name} - Shortcut"
    dest = dest_folder / f"{base_name}.lnk"
    n = 2
    while dest.exists():
        dest = dest_folder / f"{base_name} ({n}).lnk"
        n += 1

    script = (
        f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut({_ps_quote(str(dest))}); "
        f"$s.TargetPath = {_ps_quote(str(target))}; "
        f"$s.WorkingDirectory = {_ps_quote(str(target.parent))}; "
        "$s.Save()"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            check=True,
            capture_output=True,
            timeout=60,  # PowerShell alone can take over 15 s to start on a busy computer
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
        raise FsOpError(f"Could not create shortcut: {exc}") from exc

    append_op_log({"kind": "create_shortcut", "path": str(dest), "target": str(target)})
    return dest
