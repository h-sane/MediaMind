"""Name a drive without its letter (ADR-0013 rule 2)."""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path


def locate(root: Path) -> tuple[str, str, str]:
    """(volume key, volume root, path of `root` from the volume root, "/"-separated).

    A mapped letter becomes its share first, so a vault reached both ways is one volume.
    Reads only: stage 3 adds marker files for shares and vaults."""
    root = Path(root)
    if sys.platform == "win32" and len(root.drive) == 2:
        share = _mapped_share(root.drive)
        if share:
            root = Path(share).joinpath(*root.parts[1:])
    anchor = root.anchor
    inside = "/".join(root.parts[1:])
    if root.drive.startswith("\\\\"):
        return f"share:{root.drive.casefold()}", anchor, inside
    serial = _serial(anchor)
    return (f"serial:{serial}" if serial else f"unmounted:{anchor.casefold()}"), anchor, inside


def _mapped_share(drive: str) -> str | None:
    buffer = ctypes.create_unicode_buffer(1024)
    size = ctypes.c_ulong(len(buffer))
    return buffer.value if ctypes.windll.mpr.WNetGetConnectionW(drive, buffer, ctypes.byref(size)) == 0 else None


def _serial(anchor: str) -> str | None:
    if sys.platform != "win32":
        try:
            return str(os.stat(anchor).st_dev)
        except OSError:
            return None
    serial = ctypes.c_ulong()
    ok = ctypes.windll.kernel32.GetVolumeInformationW(
        anchor, None, 0, ctypes.byref(serial), None, None, None, 0)
    return f"{serial.value:08x}" if ok else None
