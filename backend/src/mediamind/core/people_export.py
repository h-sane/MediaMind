"""Export a person's files (or several people's) as one zip (docs/PEOPLE_TAB_V3_DESIGN.md).

Only reads the originals: each file is copied into the zip as it is (stored, not compressed again;
pictures and videos are compressed already, so this is as fast as copying). The zip is written
next to where it goes as `<name>.part` and renamed only once complete, so a half-made zip never
looks finished, and an existing file is never replaced.
"""

from __future__ import annotations

import logging
import os
import zipfile
from pathlib import Path

logger = logging.getLogger("mediamind.people_export")


class ExportError(ValueError):
    pass


def check_destination(dest: str) -> Path:
    """The zip to write: a .zip whose folder exists and which is not there yet."""
    path = Path(dest).expanduser()
    if path.suffix.casefold() != ".zip":
        path = path.with_name(path.name + ".zip")
    if not path.parent.is_dir():
        raise ExportError("Pick a folder that exists for the zip.")
    if path.exists():
        raise ExportError("A file with that name is already there. Pick another name.")
    return path


def _names(paths: list[Path]) -> list[str]:
    """A name inside the zip for every file: its folder's name, then its own; a clash gets (2)."""
    used: set[str] = set()
    out = []
    for p in paths:
        folder = p.parent.name or "files"
        name = f"{folder}/{p.name}"
        n = 2
        while name.casefold() in used:
            name = f"{folder}/{p.stem} ({n}){p.suffix}"
            n += 1
        used.add(name.casefold())
        out.append(name)
    return out


def _place(part: Path, dest: Path) -> None:
    """Give the finished zip its name without ever replacing a file that took the name meanwhile."""
    try:
        os.link(part, dest)  # fails if the name is taken, unlike a rename on Windows
    except FileExistsError:
        raise ExportError("A file with that name appeared while the zip was made. Nothing was replaced.") from None
    except OSError:  # a drive without hard links (FAT, exFAT): check, then rename
        if dest.exists():
            raise ExportError("A file with that name appeared while the zip was made. Nothing was replaced.")
        os.replace(part, dest)
        return
    part.unlink()


def write_zip(paths: list[Path], dest: Path, ctx=None) -> dict:
    """Copy `paths` into the zip `dest`. A file that is not there any more (moved, a drive taken
    out) is skipped and counted. Cancelling removes the unfinished zip."""
    part = dest.with_name(dest.name + ".part")
    total_bytes = 0
    skipped = 0
    written = 0
    names = _names(paths)
    logger.info("Export of %d files to %s started", len(paths), dest)
    try:
        with zipfile.ZipFile(part, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as zf:
            for i, (path, name) in enumerate(zip(paths, names)):
                if ctx is not None and ctx.cancelled():
                    raise InterruptedError
                try:
                    zf.write(path, name)
                    total_bytes += path.stat().st_size
                    written += 1
                except OSError:
                    skipped += 1
                if ctx is not None:
                    ctx.report_progress(i + 1, len(paths), "zipping",
                                        stats={"files": written, "skipped": skipped, "bytes": total_bytes})
        _place(part, dest)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    logger.info("Export done: %d files (%d bytes) to %s, %d skipped", written, total_bytes, dest, skipped)
    return {"zip": str(dest), "files": written, "skipped": skipped, "bytes": total_bytes}
