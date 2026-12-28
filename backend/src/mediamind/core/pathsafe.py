"""Path safety for the Explorer shell's whole-filesystem browsing.

Unlike the library-confined browsing in `api/routes/files.py` (every path is
resolved strictly inside one pre-registered library root), the Explorer shell
browses arbitrary OS locations starting from drives. The safety model is
therefore inverted: instead of confining to one allowed root, we resolve the
path to its real canonical location and reject it only if it falls inside a
short denylist (MediaMind's own app data, or any `.mediamind` folder).
"""

from __future__ import annotations

import os
import re
import sys
from functools import lru_cache
from pathlib import Path

from mediamind.config import LIBRARY_DATA_DIRNAME, app_data_dir


BS = chr(92)


@lru_cache(maxsize=8)
def _resolved_app_data(_override: str | None) -> Path:
    """`app_data_dir().resolve()` is a mkdir + a canonicalizing open every call;
    the result is constant for the process, so cache it. Keyed on the
    MEDIAMIND_DATA_DIR override so tests (which vary it per-test) and the
    isolated-app-data workflow still see the right directory."""
    return app_data_dir().resolve()


def _plain(raw: str) -> str | None:
    """`raw` without Windows' extended-length prefix, which `resolve()` can keep and which would
    then not compare equal to the plain app-data path. Other device paths are refused."""
    if os.name != "nt":
        return raw
    s = raw.replace("/", BS)
    if s[:4] not in (BS * 2 + "?" + BS, BS * 2 + "." + BS):
        return raw
    rest = s[4:]
    if rest[:4].upper() == "UNC" + BS:
        return BS * 2 + rest[4:]
    return rest if re.match("[A-Za-z]:", rest) and rest[2:3] == BS else None


def within(root: Path, path: str | Path) -> bool:
    """Whether a path read from a file (an index, a manifest) stays inside `root`. Textual on
    purpose: it must hold with the drive offline."""
    text = str(path)
    if not text or chr(0) in text:
        return False
    base = os.path.normcase(os.path.abspath(root))
    full = os.path.normcase(os.path.abspath(os.path.join(base, text)))
    return full == base or full.startswith(base.rstrip(os.sep) + os.sep)


def on_a_share(raw: str) -> Path | None:
    """The path of something on a network drive, judged by its name alone: None when it is local or
    not a plain absolute path. Resolving one on a vault takes up to 2.6 s (2026-12-28)."""
    from mediamind.core.volumes import _mapped_share

    raw = _plain(raw) if raw else None
    if raw is None or sys.platform != "win32":
        return None
    path = Path(raw)
    if len(path.drive) == 2 and path.is_absolute() and (share := _mapped_share(path.drive)):
        path = Path(share).joinpath(*path.parts[1:])
    if not path.drive.startswith("\\\\") or ".." in path.parts or LIBRARY_DATA_DIRNAME in path.parts:
        return None
    if _resolved_app_data(os.environ.get("MEDIAMIND_DATA_DIR")) in (path, *path.parents):
        return None
    return path


def resolve_os_path(raw: str) -> Path | None:
    """Resolve a user-supplied absolute path to a safe, real filesystem location.

    Returns None for anything unsafe or malformed: relative paths, paths that
    don't resolve to an existing file/dir, or paths inside MediaMind's own
    app data directory or any `.mediamind` folder. `Path.resolve()` collapses
    `..` and follows symlinks to their real target, so the checks below apply
    to the canonical destination, not the raw string.
    """
    if not raw:
        return None
    raw = _plain(raw)
    if raw is None:
        return None
    try:
        candidate = Path(raw)
        if not candidate.is_absolute():
            return None
        resolved = candidate.resolve()
        if not resolved.exists():
            return None
        app_data = _resolved_app_data(os.environ.get("MEDIAMIND_DATA_DIR"))
        if resolved == app_data or app_data in resolved.parents:
            return None
        if LIBRARY_DATA_DIRNAME in resolved.parts:
            return None
        return resolved
    except (OSError, ValueError):
        # Malformed path (e.g. embedded NUL) — treat as not found.
        return None
