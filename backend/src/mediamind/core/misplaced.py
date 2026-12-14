"""New pictures that landed in one person's folder but show someone else (Suggestions, stage 1).

A watched destination folder (a person's own folder, or a people folder that holds them) gets its
arrivals scanned like any other watched folder. When a file that arrives inside Kestrel's folder
names only other people (Willow, say), it is recorded here and Suggestions says "In Kestrel's
folder, but it shows Willow", with "Move to Willow's folder" and "It belongs here".

Rows live in the shared store (`misplaced_arrivals`, absolute paths), so Suggestions never opens a
folder index to show them. A row stops showing once its file is gone or moved (checked only while
its folder can be reached), or once the user answered it. Nothing here moves a file by itself.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from pathlib import Path

from mediamind.core import placement
from mediamind.core.reachability import is_root_reachable
from mediamind.store import global_people as gp_store
from mediamind.store import inbox_writes

logger = logging.getLogger(__name__)

KEPT, MOVED, GONE = "kept", "moved", "gone"


def find(named: list[placement.NamedFile], primaries: dict[str, str]) -> list[tuple[placement.NamedFile, str]]:
    """(file, owner name key) for each named file sitting inside someone's own folder (at any
    depth) that does not name that someone. A group picture that includes the owner belongs."""
    out = []
    for f in named:
        owner = placement.folder_owner(primaries, f.abs_path)
        if owner is not None and f.names and owner not in f.names:
            out.append((f, owner))
    return out


def _display_names(gp: sqlite3.Connection) -> dict[str, str]:
    out: dict[str, str] = {}
    for g in gp_store.list_global_persons(gp):
        out.setdefault(placement.name_key(g.name), g.name)
    return out


def record(gp: sqlite3.Connection, library_id: str, named: list[placement.NamedFile],
           primaries: dict[str, str]) -> int:
    """Record this batch's misplaced files (one answered "It belongs here" is not asked again).
    Returns how many from this batch are waiting."""
    found = find(named, primaries)
    if not found:
        return 0
    owner_names = _display_names(gp)
    answered = {r["path"] for r in gp.execute(
        "SELECT path FROM misplaced_arrivals WHERE resolved = ?", (KEPT,))}
    now = time.time()
    waiting = 0
    for f, owner in found:
        path = str(f.abs_path)
        if path in answered:
            continue
        names = sorted(f.names.values(), key=str.casefold)
        inbox_writes.add_misplaced(gp, library_id, path, owner, owner_names.get(owner, owner), primaries[owner],
                                   json.dumps(names), now)
        waiting += 1
    gp.commit()
    if waiting:
        logger.info("misplaced: %d new file(s) in a person's folder show someone else", waiting)
    return waiting


def open_items(gp: sqlite3.Connection, registry, primaries: dict[str, str] | None = None) -> list[dict]:
    """Every waiting row whose file is still where it arrived. Each says where the file could go:
    `move_to` (that person's folder) when it shows exactly one person who has a folder."""
    primaries = placement.primary_folders(gp) if primaries is None else primaries
    reachable: dict[str, bool] = {}
    gone: list[int] = []
    out = []
    for r in gp.execute("SELECT * FROM misplaced_arrivals WHERE resolved IS NULL ORDER BY at DESC, id DESC"):
        lib = registry.get(r["library_id"])
        if lib is not None:
            if lib.id not in reachable:
                reachable[lib.id] = is_root_reachable(Path(lib.root))
            if reachable[lib.id] and not os.path.isfile(r["path"]):
                gone.append(r["id"])
                continue
        names = json.loads(r["names"])
        keys = [placement.name_key(n) for n in names]
        move_to = primaries.get(keys[0]) if len(keys) == 1 else None
        out.append({"id": r["id"], "library_id": r["library_id"], "library_name": lib.name if lib else "",
                    "path": r["path"], "owner_name": r["owner_name"], "owner_folder": r["owner_folder"],
                    "names": names, "move_to": move_to, "at": r["at"]})
    if gone:
        inbox_writes.resolve_misplaced(gp, gone, GONE)
        gp.commit()
    return out


def get(gp: sqlite3.Connection, item_id: int) -> sqlite3.Row | None:
    return gp.execute("SELECT * FROM misplaced_arrivals WHERE id = ? AND resolved IS NULL", (item_id,)).fetchone()


def resolve(gp: sqlite3.Connection, item_id: int, how: str) -> None:
    inbox_writes.resolve_misplaced(gp, [item_id], how)
    gp.commit()
