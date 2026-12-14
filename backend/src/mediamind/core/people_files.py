"""The files side of the People page (docs/PEOPLE_TAB_V3_DESIGN.md): every indexed file under the
registered folders, arranged by folder, built from one read of the index.

`FileTree` answers "every file at or below this folder" and "what is in this folder" without
touching the drive: a person's own folder, a group folder in the Folders view and the tiles of a
level are all walks of this tree, which is made once per snapshot in O(N) for N files.
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

DirKey = tuple[int, str]  # (volume id, the folder's path from the volume root, casefolded)


def norm(path: str) -> str:
    """One spelling of an absolute path, for lookups."""
    return os.path.normcase(os.path.normpath(path))


@dataclass
class Dir:
    key: DirKey
    path: str  # absolute, as the user spells it
    name: str
    parent: DirKey | None
    children: list[DirKey] = field(default_factory=list)
    files: list[int] = field(default_factory=list)  # files directly in it
    total: int = 0  # files in it and below
    homes: list[str] = field(default_factory=list)  # people whose own folder this is
    people_below: int = 0  # people whose own folder is at or below it


class FileTree:
    def __init__(self, dirs: dict[DirKey, Dir], tops: list[DirKey]):
        self.dirs = dirs
        self.tops = sorted(tops, key=lambda k: dirs[k].name.casefold())
        self._by_path = {norm(d.path): k for k, d in dirs.items()}

    def locate(self, abs_path: str | None) -> DirKey | None:
        return self._by_path.get(norm(abs_path)) if abs_path else None

    def under(self, key: DirKey | None) -> list[int]:
        """Every file at or below a folder: O(files below + folders below)."""
        if key is None or key not in self.dirs:
            return []
        out: list[int] = []
        stack = [key]
        while stack:
            d = self.dirs[stack.pop()]
            out.extend(d.files)
            stack.extend(d.children)
        return out

    def ancestors(self, key: DirKey) -> list[Dir]:
        """The folders above, nearest first, up to the top registered folder."""
        out: list[Dir] = []
        up = self.dirs[key].parent
        while up is not None:
            out.append(self.dirs[up])
            up = self.dirs[up].parent
        return out

    def mark_homes(self, homes: dict[DirKey, list[str]]) -> None:
        for key, people in homes.items():
            self.dirs[key].homes = people
            for d in [self.dirs[key], *self.ancestors(key)]:
                d.people_below += len(people)


def build_tree(conn: sqlite3.Connection) -> FileTree:
    """One pass over the files table. Files no registered folder holds (a folder removed from the
    app keeps its rows until they are swept) are left out."""
    roots = {r[0]: r[1] for r in conn.execute("SELECT id, root FROM volumes")}
    folders: dict[DirKey, str] = {}
    for vol, path in conn.execute("SELECT volume_id, path FROM folders"):
        folders[(vol, path.casefold())] = path
    dirs: dict[DirKey, Dir] = {}
    tops: list[DirKey] = []

    def is_top(key: DirKey) -> bool:
        vol, k = key
        parts = k.split("/") if k else []
        return key in folders and not any((vol, "/".join(parts[:i])) in folders for i in range(len(parts)))

    def ensure(vol: int, rel: str) -> DirKey:
        key = (vol, rel.casefold())
        if key in dirs:
            return key
        top = is_top(key)
        parent = None if top else ensure(vol, rel.rpartition("/")[0] if "/" in rel else "")
        absolute = str(Path(roots.get(vol, "")).joinpath(*rel.split("/"))) if rel else roots.get(vol, "")
        dirs[key] = Dir(key=key, path=absolute, name=rel.rpartition("/")[2] or absolute, parent=parent)
        if parent is None:
            tops.append(key)
        else:
            dirs[parent].children.append(key)
        return key

    inside: dict[DirKey, bool] = {}

    def held(vol: int, dir_key: str) -> bool:
        key = (vol, dir_key)
        if key not in inside:
            parts = dir_key.split("/") if dir_key else []
            inside[key] = any((vol, "/".join(parts[:i])) in folders for i in range(len(parts), -1, -1))
        return inside[key]

    for key, path in folders.items():
        if is_top(key):
            ensure(key[0], path)
    for fid, vol, path in conn.execute("SELECT id, volume_id, path FROM files"):
        rel = path.rpartition("/")[0]
        if not held(vol, rel.casefold()):
            continue
        dirs[ensure(vol, rel)].files.append(fid)
    for key, path in folders.items():
        if key not in dirs:
            ensure(key[0], path)  # a registered folder inside another, with no files yet

    for d in sorted(dirs.values(), key=lambda d: -d.key[1].count("/") - (1 if d.key[1] else 0)):
        d.total += len(d.files)
        if d.parent is not None:
            dirs[d.parent].total += d.total
    for d in dirs.values():
        d.children.sort(key=lambda k: dirs[k].name.casefold())
    return FileTree(dirs, tops)


BATCH = 900  # below SQLite's bound-variable limit on every build


def rows(conn: sqlite3.Connection, ids: list[int], roots: dict[int, str] | None = None) -> dict:
    """The files of `ids` in a compact shape for the page: each folder once in `dirs`, each file as
    [file id, folder index, name, kind, size, mtime], newest first. O(k log N) for k files."""
    if roots is None:
        roots = {r[0]: r[1] for r in conn.execute("SELECT id, root FROM volumes")}
    found = []
    for i in range(0, len(ids), BATCH):
        chunk = ids[i:i + BATCH]
        found.extend(conn.execute(
            f"SELECT id, volume_id, path, kind, size, mtime FROM files WHERE id IN ({','.join('?' * len(chunk))})",
            chunk))
    found.sort(key=lambda r: (-r[5], r[2]))
    dirs: list[str] = []
    index: dict[tuple[int, str], int] = {}
    out = []
    for fid, vol, path, kind, size, mtime in found:
        rel, _, name = path.rpartition("/")
        at = index.get((vol, rel))
        if at is None:
            at = index[(vol, rel)] = len(dirs)
            dirs.append(str(Path(roots.get(vol, "")).joinpath(*rel.split("/"))) if rel else roots.get(vol, ""))
        out.append([fid, at, name, kind, size, mtime])
    return {"dirs": dirs, "files": out}


def paths(conn: sqlite3.Connection, ids: list[int]) -> list[Path]:
    """Absolute paths of these files, for an export."""
    roots = {r[0]: r[1] for r in conn.execute("SELECT id, root FROM volumes")}
    out = []
    for i in range(0, len(ids), BATCH):
        chunk = ids[i:i + BATCH]
        for vol, path in conn.execute(
                f"SELECT volume_id, path FROM files WHERE id IN ({','.join('?' * len(chunk))})", chunk):
            out.append(Path(roots.get(vol, "")).joinpath(*path.split("/")))
    return out
