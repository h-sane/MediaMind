"""Which drive a path is on, and how many files a long job may read from it at once.

The scheduler (core/jobs.py) runs one long job per drive; this module gives that job its
reader count. Measured and published reasons (docs/WORK_SCHEDULING.md):
- An SSD gains from parallel reads up to about 8 (plateau after that).
- A spinning disk loses 2-10x on parallel *sequential* reads: the heads jump between files.
- A network share or encrypted vault (WebDAV/WinFsp) serves big files over one link; parallel
  whole-video reads there were what timed files out, so it gets a small count.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from mediamind.core.safety import _RECYCLE_SAFE_FILESYSTEMS, filesystem_name, is_network_location

logger = logging.getLogger("mediamind.drives")

SSD_READERS = 8
HDD_READERS = 2
# Calibration knob. Measured on a vault over cloud storage (2026-12-10): reads of different files
# overlap, so 4 videos at once took half as long each as one; 8 took three times longer than 4.
REMOTE_READERS = int(os.environ.get("MEDIAMIND_REMOTE_READERS", "4"))


def drive_key(path: Path | str) -> str:
    """A name for the drive `path` is on: "C:", or "\\\\server\\share" for a UNC path. Only
    compared, never opened. A vault reached both by a UNC path and a mapped letter counts as
    two drives; jobs on it then share less, never more, than they should."""
    text = str(path)
    if text.startswith(("\\\\", "//")):
        parts = [p for p in text.replace("/", "\\").split("\\") if p]
        return ("\\\\" + "\\".join(parts[:2])).lower()
    drive = os.path.splitdrive(text)[0]
    return drive.upper() if drive else "/"


_workers_by_drive: dict[str, int] = {}
_kinds_by_drive: dict[str, str] = {}


def read_workers(path: Path | str) -> int:
    """How many files a long job may read at once from `path`'s drive. Decided once per drive."""
    key = drive_key(path)
    if key not in _workers_by_drive:
        kind = _drive_kind(Path(path), key)
        workers = max(1, {"remote": REMOTE_READERS, "hdd": HDD_READERS, "unknown": HDD_READERS}.get(kind, SSD_READERS))
        logger.info("Drive %s is %s: long jobs read %d files at once", key if kind != "remote" else "(network)",
                    kind, workers)
        _workers_by_drive[key] = workers
        _kinds_by_drive[key] = kind
    return _workers_by_drive[key]


# Most of what a small file costs on a network drive is waiting for its answers, and those overlap
# between files.
REMOTE_COPIES = 4


def copies_at_once(source: Path, dest: Path) -> int:
    """How many files to copy side by side: several when a network drive or vault is involved."""
    kinds = {_drive_kind(p, drive_key(p)) for p in (source, dest)}
    return REMOTE_COPIES if "remote" in kinds and "hdd" not in kinds else 1


# Measured on a vault over cloud storage (2026-12-23, 424 pictures not read before): opening one takes
# about a second whatever its size, and those waits overlap. 3 at once gave 2.7 pictures a second,
# 8 to 16 gave 4 to 8.5; at 32 each waited three times as long for the same total.
REMOTE_PICTURE_READERS = 12


def picture_readers(path: Path | str) -> int:
    """How many pictures a long job may read at once from `path`'s drive. More than videos on a remote
    one: a video fills the connection, a picture only waits for its file to open."""
    workers = read_workers(path)
    return REMOTE_PICTURE_READERS if _kinds_by_drive.get(drive_key(path)) == "remote" else workers


def _drive_kind(path: Path, key: str) -> str:
    if is_network_location(path):
        return "remote"
    if sys.platform != "win32" or not key.endswith(":"):
        return "ssd"
    fs = filesystem_name(path)
    if fs is not None and fs.upper() not in _RECYCLE_SAFE_FILESYSTEMS:
        return "remote"  # a WinFsp/Dokan vault mounted as a letter
    try:
        import ctypes

        if ctypes.windll.kernel32.GetDriveTypeW(f"{key}\\") == 2:  # DRIVE_REMOVABLE: USB sticks, card readers
            return "hdd"
    except Exception:
        pass
    penalty = _seek_penalty(key)
    # No answer: often a USB disk whose bridge hides it, the likeliest spinning disk of all.
    return "unknown" if penalty is None else "hdd" if penalty else "ssd"


def _seek_penalty(key: str) -> bool | None:
    """Whether Windows says the volume's disk has a seek penalty (a spinning disk); None
    when it doesn't say."""
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.windll.kernel32
        k32.CreateFileW.restype = wintypes.HANDLE
        handle = k32.CreateFileW(f"\\\\.\\{key}", 0, 3, None, 3, 0, None)  # no access rights needed; share r/w; OPEN_EXISTING
        if handle in (None, wintypes.HANDLE(-1).value):
            return None
        try:
            query = (ctypes.c_uint32 * 3)(7, 0, 0)  # StorageDeviceSeekPenaltyProperty, PropertyStandardQuery
            out = (ctypes.c_uint8 * 12)()  # DEVICE_SEEK_PENALTY_DESCRIPTOR: Version, Size, IncursSeekPenalty
            returned = wintypes.DWORD()
            ok = k32.DeviceIoControl(wintypes.HANDLE(handle), 0x2D1400, query, ctypes.sizeof(query),
                                     out, ctypes.sizeof(out), ctypes.byref(returned), None)
            if not ok or returned.value < 9:
                return None
            return out[8] != 0
        finally:
            k32.CloseHandle(wintypes.HANDLE(handle))
    except Exception:
        return None
