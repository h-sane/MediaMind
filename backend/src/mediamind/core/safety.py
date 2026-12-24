"""File-operation machinery with the V0 safety guarantees.

Invariants (see CLAUDE.md — these are non-negotiable):
- Moves are copy-then-delete: a mid-run failure never loses data.
- Destination collisions get unique names; nothing is overwritten.
- Every operation is recorded in a manifest (audit trail).
- dry_run=True changes nothing on disk but produces the full plan/manifest.
- Execution ends with a verifiable count check (report.ok).
- Removals go to the OS recycle bin (send2trash), never hard-deleted.
"""

from __future__ import annotations

import csv
import logging
import os
import shutil
import stat
import sys
import time
import uuid
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import Callable

from mediamind.core import departed, journal
from mediamind.core.file_claims import claim

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FileOp:
    """A planned operation: deliver `source` into `dest_folder`."""

    source: Path
    dest_folder: Path
    mode: str = "move"  # "move" | "copy"


@dataclass
class ManifestEntry:
    source: str
    action: str  # moved | copied | trashed | error | dry-run-<action>
    destination: str
    error: str = ""


@dataclass
class ExecutionReport:
    planned: int = 0
    handled: int = 0
    entries: list[ManifestEntry] = field(default_factory=list)
    errors: list[ManifestEntry] = field(default_factory=list)
    manifest_path: Path | None = None

    @property
    def ok(self) -> bool:
        """Safety check: every planned operation was handled without error."""
        return self.handled == self.planned and not self.errors


def unique_destination(folder: Path, src: Path) -> Path:
    """Collision-safe destination path inside `folder` (V0 `_uniq`)."""
    if not folder.is_dir():
        folder.mkdir(parents=True, exist_ok=True)
    dest = folder / src.name
    n = 1
    while dest.exists():
        dest = folder / f"{src.stem}_{n}{src.suffix}"
        n += 1
    return dest


def _same_volume(a: Path, b: Path) -> bool:
    """Same check `fsops.py` already uses for its atomic-move fast path."""
    try:
        return os.stat(a).st_dev == os.stat(b).st_dev
    except OSError:
        return False


def _copy_bytes(source: str, dest: str) -> None:
    """Copy the contents and flush them to disk before the caller removes the source: written is
    not yet safe from a power cut. One handle for both, because opening the copy again on a vault
    or network drive costs as much as a small file."""
    with open(source, "rb") as src, open(dest, "wb") as out:
        shutil.copyfileobj(src, out, 1 << 20)
        out.flush()
        os.fsync(out.fileno())


def _fsync_dir(path: Path) -> None:
    """Flush a directory's own metadata (the new entry the copy just added)
    so the entry itself survives a crash, not just the file's bytes. POSIX
    only — Windows has no directory file descriptor to fsync (NTFS's own
    metadata journaling covers this case there instead)."""
    if sys.platform == "win32":
        return
    fd = os.open(str(path), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def copy_durably(source: Path, dest: Path) -> None:
    """Copy under a temporary name and take the real one only once the copy is whole and flushed,
    so a failed copy never leaves half a file that looks like the picture. Refuses a source that
    changed while it was read (a download still arriving), which the caller then keeps."""
    part = dest.with_name(dest.name + ".mmpart")
    before = source.stat()
    try:
        _copy_bytes(str(source), str(part))
        shutil.copystat(str(source), str(part))  # after the flush: a read-only flag would block it
        after = source.stat()
        if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
            raise OSError(f"{source.name} changed while it was being copied")
        (os.rename if sys.platform == "win32" else os.replace)(str(part), str(dest))
    except BaseException:
        part.unlink(missing_ok=True)
        raise


def is_junction(entry: os.DirEntry | Path | str) -> bool:
    """A Windows folder junction or mount point: it passes for a plain folder (not a symlink),
    but its files live somewhere else, possibly outside the folder being worked on."""
    try:
        st = entry.stat(follow_symlinks=False) if isinstance(entry, os.DirEntry) else os.lstat(entry)
    except OSError:
        return False
    return getattr(st, "st_reparse_tag", 0) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)


def _flush_manifest(path: Path | None, entries: list[ManifestEntry], written: int) -> int:
    """Add the rows not yet on disk, so a batch that stops midway still has its record. Returns
    how many are written."""
    if path is None or (written and written == len(entries)):
        return written
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a" if written else "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        if not written:
            writer.writerow(["source", "action", "destination", "error"])
        for e in entries[written:]:
            writer.writerow([e.source, e.action, e.destination, e.error])
    return len(entries)


def _write_manifest(path: Path, entries: list[ManifestEntry]) -> None:
    _flush_manifest(path, entries, 0)


def execute(
    ops: list[FileOp],
    manifest_path: Path | None = None,
    dry_run: bool = False,
    on_progress: Callable[[int, int], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    on_place: Callable[[Path], None] | None = None,
    on_moved: Callable[[str, str], None] | None = None,
) -> ExecutionReport:
    """Execute delivery operations with copy-then-delete semantics.

    Multiple ops may share a source (e.g. copy to several folders); the
    original is deleted only after ALL its copies succeeded, and only for
    "move" mode. A per-op failure is recorded and never aborts the batch.

    `on_progress(handled_plus_errored, total)` / `should_cancel()` mirror
    `trash()`'s identical parameters — called once per *source* (a group of
    ops sharing one file), so a background job can report progress and offer
    cancellation on a large batch. Cooperative cancellation is safe here for
    the same reason it is in `trash()`: each source's group of ops either
    fully completes or is never started, so whatever hasn't been reached yet
    is simply left untouched.

    `on_place(path)` is told where a file goes before it appears there (from the copying threads);
    `on_moved(source, destination)` once it has moved, one call at a time.
    """
    report = ExecutionReport(planned=len(ops))

    # Write-ahead journal (ADR-0005): records this batch off-drive so an
    # interruption (unmount/crash/power-loss) mid-run is auto-resumed on next
    # launch. No-op for dry runs and when journaling isn't configured (tests).
    # The journal is deleted only when execute() returns normally.
    journal_path = None if dry_run else journal.begin(ops)
    _execute_body(ops, report, dry_run, on_progress, should_cancel, manifest_path, on_place, on_moved)
    journal.finish(journal_path)  # not in a finally: an exception must leave it for the resume
    return report


def _execute_body(
    ops: list[FileOp],
    report: ExecutionReport,
    dry_run: bool,
    on_progress: Callable[[int, int], None] | None,
    should_cancel: Callable[[], bool] | None,
    manifest_path: Path | None,
    on_place: Callable[[Path], None] | None,
    on_moved: Callable[[str, str], None] | None,
) -> ExecutionReport:
    # Group by source so move-deletion happens once, after all copies.
    by_source: dict[Path, list[FileOp]] = {}
    for op in ops:
        by_source.setdefault(op.source, []).append(op)

    places = _Places(ops, on_place)
    written = _flush_manifest(manifest_path, report.entries, 0)

    def record(delivered: tuple[int, list[ManifestEntry]]) -> None:
        nonlocal written
        handled, entries = delivered
        report.handled += handled
        report.entries += entries
        report.errors += [e for e in entries if e.action == "error"]
        written = _flush_manifest(manifest_path, report.entries, written)
        if on_moved is not None:
            for e in entries:
                if e.action == "moved":
                    on_moved(e.source, e.destination)
        if on_progress is not None:
            on_progress(report.handled + len(report.errors), len(ops))

    def left():
        for source, source_ops in by_source.items():
            if should_cancel is not None and should_cancel():
                return
            yield source, source_ops

    at_once = 1 if dry_run else _copies_at_once(by_source)
    if at_once == 1:
        for source, source_ops in left():
            record(_deliver(source, source_ops, places, dry_run))
    else:
        # Only the copying is shared out; the manifest and the progress stay on this thread.
        with ThreadPoolExecutor(at_once) as pool:
            waiting, more = set(), left()
            while True:
                while len(waiting) < at_once and (item := next(more, None)) is not None:
                    waiting.add(pool.submit(_deliver, *item, places, dry_run))
                if not waiting:
                    break
                done, waiting = wait(waiting, return_when=FIRST_COMPLETED)
                for future in done:
                    record(future.result())

    if manifest_path is not None:
        _flush_manifest(manifest_path, report.entries, written)
        report.manifest_path = manifest_path
    return report


def _copies_at_once(by_source: dict[Path, list[FileOp]]) -> int:
    from mediamind.core.drives import copies_at_once

    pairs = {(source.parent, op.dest_folder) for source, ops in by_source.items() for op in ops}
    return min((copies_at_once(a, b) for a, b in pairs), default=1) if len(by_source) > 1 else 1


class _Places:
    """Free names in the destination folders, and which folders share a drive. A folder that takes
    several files is listed once: asking the drive about every name made half the time of moving a
    small picture to a vault."""

    def __init__(self, ops: list[FileOp], on_place: Callable[[Path], None] | None = None) -> None:
        self._on_place = on_place or (lambda path: None)
        self._arriving = Counter(op.dest_folder for op in ops)
        self._taken: dict[Path, set[str] | None] = {}
        self._same: dict[tuple[Path, Path], bool] = {}
        self._lock = Lock()

    def take(self, folder: Path, source: Path) -> Path:
        path = self._free(folder, source)
        self._on_place(path)
        return path

    def _free(self, folder: Path, source: Path) -> Path:
        """A path for `source` in `folder` that no file has and no other caller was given."""
        with self._lock:
            if folder not in self._taken:
                folder.mkdir(parents=True, exist_ok=True)
                self._taken[folder] = {os.path.normcase(n) for n in os.listdir(folder)} if self._arriving[folder] > 3 else None
            listed = self._taken[folder]
            if listed is None:
                return unique_destination(folder, source)
            name, n = source.name, 1
            while os.path.normcase(name) in listed or (sys.platform != "win32" and (folder / name).exists()):
                name = f"{source.stem}_{n}{source.suffix}"
                n += 1
            listed.add(os.path.normcase(name))
            return folder / name

    def same_drive(self, source: Path, folder: Path) -> bool:
        key = (source.parent, folder)
        with self._lock:
            if key not in self._same:
                self._same[key] = _same_volume(source, folder)
            return self._same[key]


def _deliver(source: Path, source_ops: list[FileOp], places: _Places, dry_run: bool) -> tuple[int, list[ManifestEntry]]:
    """Everything planned for one file: (how many ops were handled, manifest rows)."""
    handled = 0
    entries: list[ManifestEntry] = []

    def failed(exc: Exception, note: str = "") -> None:
        gone = isinstance(exc, FileNotFoundError) and not os.path.lexists(source)
        entries.append(ManifestEntry(str(source), "error", "", error=(
            f"{source.name} is not there any more: it was removed or moved meanwhile" if gone else f"{note}{exc}")))

    if dry_run:
        for op in source_ops:
            entries.append(ManifestEntry(str(source), "dry-run-moved" if op.mode == "move" else "dry-run-copied",
                                         str(op.dest_folder / source.name)))
        return len(entries), entries

    with claim([source]):
        # Fast path: a lone same-volume move needs neither copy-then-delete
        # nor fsync — a rename is itself atomic (the same rule
        # fsops.move_one already uses), a *stronger* guarantee than
        # copy-then-delete for this one-op case. A source fanning out to
        # multiple destinations (a copy alongside a move) still needs the
        # copy-then-delete path below so the original survives until every
        # copy has succeeded.
        if len(source_ops) == 1 and source_ops[0].mode == "move":
            folder = source_ops[0].dest_folder
            try:
                dest = places.take(folder, source)
                if places.same_drive(source, folder):
                    # Windows rename refuses an existing target; replace would overwrite a
                    # file that appeared there after the name was picked.
                    (os.rename if sys.platform == "win32" else os.replace)(str(source), str(dest))
                    entries.append(ManifestEntry(str(source), "moved", str(dest)))
                    departed.moved(source, dest)
                    return 1, entries
                copy_durably(source, dest)
                handled = 1
                entries.append(ManifestEntry(str(source), "moved", str(dest)))
            except Exception as exc:  # never abort the batch on one bad file
                failed(exc)
                return 0, entries
            copied_dest_dirs = {dest.parent}
        else:
            copied_dest_dirs = set()
            for op in source_ops:
                try:
                    dest = places.take(op.dest_folder, source)
                    copy_durably(source, dest)
                    copied_dest_dirs.add(dest.parent)
                    entries.append(ManifestEntry(str(source), "moved" if op.mode == "move" else "copied", str(dest)))
                    handled += 1
                except Exception as exc:
                    failed(exc)
        # copy-then-delete: originals only removed when every copy succeeded,
        # and only after each copy's bytes and its directory entry are
        # durable — otherwise a crash between copy and delete could lose the
        # not-yet-flushed copy while the source is already gone.
        if handled == len(source_ops) and any(op.mode == "move" for op in source_ops):
            try:
                for d in copied_dest_dirs:
                    _fsync_dir(d)
                source.unlink()
                departed.moved(source, dest)
            except OSError as exc:
                failed(exc, "copied but not deleted: ")
    return handled, entries


def is_network_location(path: Path) -> bool:
    """True if `path` lives on a network share (UNC path, mapped network
    drive, or WebDAV/virtual-vault mount like Cryptomator) — locations the
    Windows Recycle Bin fundamentally cannot use, the same way real Explorer
    can only offer "permanently delete" for these paths, never "move to
    Recycle Bin"."""
    text = str(path)
    if text.startswith("\\\\") or text.startswith("//"):
        return True
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        drive = os.path.splitdrive(text)[0]
        if not drive:
            return False
        DRIVE_REMOTE = 4
        return ctypes.windll.kernel32.GetDriveTypeW(f"{drive}\\") == DRIVE_REMOTE
    except Exception:
        return False


_RECYCLE_SAFE_FILESYSTEMS = {"NTFS", "REFS", "FAT32", "EXFAT", "FAT", "CDFS"}


def filesystem_name(path: Path) -> str | None:
    """Volume filesystem name (e.g. "NTFS") for `path`'s drive, or None if it
    can't be determined. WinFsp/Dokan-style virtual mounts (encrypted vaults
    like Cryptomator) commonly report a custom filesystem name here even
    though `GetDriveTypeW` calls them DRIVE_FIXED like a normal local disk —
    this is how `recycle_bin_supported` catches them."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        drive = os.path.splitdrive(str(path))[0]
        if not drive:
            return None
        fs_buf = ctypes.create_unicode_buffer(261)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(
            ctypes.c_wchar_p(f"{drive}\\"),
            None, 0, None, None, None,
            fs_buf, ctypes.sizeof(fs_buf) // ctypes.sizeof(ctypes.c_wchar),
        )
        return fs_buf.value if ok else None
    except Exception:
        return None


def recycle_bin_supported(path: Path) -> bool:
    """True only when the Recycle Bin can reliably accept files at `path`.

    Used to decide *before* attempting a delete whether to ask for a normal
    "move to Recycle Bin" confirmation or a "this will be permanently
    deleted" one — replacing a reactive try-then-fallback flow. False for
    network locations (see `is_network_location`) and any filesystem outside
    a known-good allow-list (catches WinFsp/Dokan virtual-vault mounts, which
    report as DRIVE_FIXED but often aren't NTFS). An allow-list rather than
    "NTFS-only" avoids wrongly flagging ordinary FAT32/exFAT removable
    drives, which do support the Recycle Bin. Unknown filesystem names stay
    optimistic (True) — `_friendly_trash_error`'s reactive fallback remains
    the backstop for anything this heuristic misses.
    """
    if is_network_location(path):
        return False
    if sys.platform != "win32":
        return True
    fs = filesystem_name(path)
    if fs is None:
        return True
    return fs.upper() in _RECYCLE_SAFE_FILESYSTEMS


def _friendly_trash_error(path: Path, exc: Exception) -> str:
    """`send2trash`'s Windows backend raises a bare `OSError` wrapping a COM
    HRESULT with little to no human-readable text. On a network/virtual
    drive that failure is not a transient per-file glitch — the Recycle Bin
    API categorically does not work there, exactly like double-clicking
    Delete on the same file in real Explorer would skip the Recycle Bin and
    ask to permanently delete instead. Surface that as an explanation, not
    the raw HRESULT."""
    if is_network_location(path):
        return (
            "This file is on a network or virtual drive — Windows' Recycle Bin "
            "does not support these locations, so it could not be trashed. "
            "The file was not changed."
        )
    return str(exc) or "Could not move this file to the Recycle Bin"


def trash(
    paths: list[Path],
    manifest_path: Path | None = None,
    dry_run: bool = False,
    permanent: bool = False,
    on_progress: Callable[[int, int], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> ExecutionReport:
    """Send files to the OS recycle bin (recoverable). Never hard-deletes
    unless `permanent=True` — an explicit, separately-confirmed fallback for
    locations (network/virtual drives) where the Recycle Bin is unavailable.

    `on_progress(handled_plus_errored, total)` is called after each file if
    given — lets a long batch report progress to a background job.
    `should_cancel()` is checked before each file if given — cooperative
    cancellation is safe here since each trash/delete is a single atomic
    operation; whatever hasn't been reached yet is simply left untouched.
    """
    from send2trash import send2trash

    report = ExecutionReport(planned=len(paths))
    written = _flush_manifest(manifest_path, report.entries, 0)
    for path in paths:
        if should_cancel is not None and should_cancel():
            break
        try:
            if dry_run:
                action = "dry-run-deleted" if permanent else "dry-run-trashed"
                report.entries.append(ManifestEntry(str(path), action, ""))
            elif permanent:
                if path.is_dir() and not os.path.islink(path):
                    shutil.rmtree(path)
                else:
                    os.remove(path)
                report.entries.append(ManifestEntry(str(path), "deleted", ""))
            else:
                send2trash(str(path))
                report.entries.append(ManifestEntry(str(path), "trashed", ""))
            if not dry_run:
                departed.note(path)
            report.handled += 1
        except Exception as exc:
            message = str(exc) if permanent else _friendly_trash_error(path, exc)
            entry = ManifestEntry(str(path), "error", "", error=message)
            report.entries.append(entry)
            report.errors.append(entry)
        written = _flush_manifest(manifest_path, report.entries, written)
        if on_progress is not None:
            on_progress(report.handled + len(report.errors), len(paths))
    if manifest_path is not None:
        _flush_manifest(manifest_path, report.entries, written)
        report.manifest_path = manifest_path
    return report


def new_manifest_path(library_data_dir: Path, kind: str) -> Path:
    """Timestamped manifest location, never one already taken by a batch in the same second."""
    stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    return library_data_dir / "manifests" / f"{stamp}_{kind}.csv"
