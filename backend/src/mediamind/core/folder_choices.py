"""Folders inside a scanned folder that the user set aside, by place.

Ignored: MediaMind acts as if the folder was not there. No scan walks into it, nothing arriving in
it is read, and what was known about its files is out of the index (core/ignored_folders.py keeps it
aside, so it can come back). Not watched: only what arrives there by itself is left alone; what is
known stays.

Kept in a file of its own and not in libraries.json: an older MediaMind sharing that file fails on
a field it does not know, and drops what it does not know when it saves.

ponytail: by path, so a folder renamed in Explorer is an unknown folder again; follow the rename in
core/moved_outside.py if that bites.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Callable, Iterable

from mediamind.config import app_data_dir, replace_file

FILENAME = "folder_choices.json"

_lock = threading.RLock()
_kept: tuple[tuple[str, int | None], dict[str, str], dict[str, str]] | None = None  # (file, date), ignored, unwatched


def key(path: str | os.PathLike) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _load() -> tuple[dict[str, str], dict[str, str]]:
    """(ignored, not watched), each key -> path as given. Read again when the file changed: the
    engine, its pages process and the command line share it."""
    global _kept
    file = app_data_dir() / FILENAME
    try:
        stamp = (str(file), os.stat(file).st_mtime_ns)
    except OSError:
        stamp = (str(file), None)
    with _lock:
        if _kept is not None and _kept[0] == stamp:
            return _kept[1], _kept[2]
        data: dict = {}
        if stamp[1] is not None:
            try:
                data = json.loads(file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                if _kept is not None and _kept[0][0] == stamp[0]:
                    return _kept[1], _kept[2]  # busy for a moment: what was read last stands
                raise
        ignored, unwatched = ({key(p): p for p in data.get(name, [])} for name in ("ignored", "unwatched"))
        _kept = (stamp, ignored, unwatched)
        return ignored, unwatched


def _save(ignored: dict[str, str], unwatched: dict[str, str]) -> None:
    global _kept
    file = app_data_dir() / FILENAME
    file.parent.mkdir(parents=True, exist_ok=True)
    tmp = file.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"ignored": sorted(ignored.values()), "unwatched": sorted(unwatched.values())}, indent=2),
                   encoding="utf-8")
    replace_file(tmp, file)
    _kept = None


def _at_or_above(table: dict[str, str], path: str | os.PathLike, top: str | None = None) -> str | None:
    """The entry that is `path` or a folder holding it; with `top`, only one strictly below it."""
    if not table:
        return None
    at = key(path)
    stop = key(top) if top is not None else None
    while at != stop:
        if at in table:
            return table[at]
        up = os.path.dirname(at)
        if up == at:
            return None
        at = up
    return None


def ignored_at(path: str | os.PathLike) -> str | None:
    """The ignored folder that is, or holds, this file or folder."""
    return _at_or_above(_load()[0], path)


def ignored_test() -> Callable[[str | os.PathLike], bool]:
    """`ignored_at` for a long list of paths: the choices are looked up once."""
    ignored = _load()[0]
    return lambda path: _at_or_above(ignored, path) is not None


def unwatched_test(root: str | os.PathLike) -> Callable[[str | os.PathLike], bool]:
    """Whether the watch on `root` leaves a file or folder alone, for a long list of them."""
    ignored, unwatched = _load()
    top = str(root)
    return lambda path: _at_or_above(ignored, path) is not None or _at_or_above(unwatched, path, top) is not None


def under(root: str | os.PathLike) -> tuple[list[str], list[str]]:
    """(ignored, not watched) folders strictly below `root`."""
    prefix = key(root).rstrip("\\/") + os.sep
    return tuple([p for k, p in sorted(table.items()) if k.startswith(prefix)] for table in _load())  # type: ignore[return-value]


def change(*, ignore: Iterable[str | Path] = (), restore: Iterable[str | Path] = (),
           unwatch: Iterable[str | Path] = (), watch: Iterable[str | Path] = ()) -> None:
    with _lock:
        ignored, unwatched = map(dict, _load())
        before = dict(ignored), dict(unwatched)
        for table, add, drop in ((ignored, ignore, restore), (unwatched, unwatch, watch)):
            for p in drop:
                table.pop(key(p), None)
            for p in add:
                table[key(p)] = str(p)
        if (ignored, unwatched) != before:
            _save(ignored, unwatched)
