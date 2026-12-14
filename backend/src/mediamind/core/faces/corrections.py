"""Naming or un-naming a face in every registered folder that holds that file.

Folders are often registered inside one another, each with its own index of the same file. An
answer given in one must hold in all, or the People view brings the old name back from another.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

from mediamind.core.faces import teach
from mediamind.store.db import open_library_db, reads_unified
from mediamind.store.face_assignments import ASSIGNMENT_IOU_THRESHOLD
from mediamind.store.file_lookup import faces_at
from mediamind.store.rejected_faces import _iou

logger = logging.getLogger("mediamind.corrections")


def _seen(conn: sqlite3.Connection, root: Path, face_ids: list[int]) -> list[tuple]:
    """(absolute path, provider, frame, box, name before) of each face."""
    out = []
    for fid in face_ids:
        f = teach._face_row(conn, fid)
        if f is None:
            continue
        rel = conn.execute("SELECT path FROM files WHERE id = ?", (f["file_id"],)).fetchone()["path"]
        out.append((root / rel, f["provider_id"], f["frame_no"],
                    (f["bbox_x1"], f["bbox_y1"], f["bbox_x2"], f["bbox_y2"]), f["name"]))
    return out


def _same_faces(conn: sqlite3.Connection, rel: str, provider_id: str, frame_no: int, box: tuple) -> list:
    rows = faces_at(conn, rel, provider_id, frame_no)
    return [r for r in rows
            if _iou((r["bbox_x1"], r["bbox_y1"], r["bbox_x2"], r["bbox_y2"]), box) >= ASSIGNMENT_IOU_THRESHOLD]


def _spread(registry, library_id: str, seen: list[tuple], name: str | None) -> None:
    """`name` None: "not them", applied only where the face still carries the name it lost here."""
    for lib in registry.list():
        if lib.id == library_id:
            continue
        mine = [s for s in seen if s[0].is_relative_to(lib.root)]
        if not mine:
            continue
        try:
            conn = open_library_db(lib.root)
            try:
                for path, provider_id, frame_no, box, was in mine:
                    for r in _same_faces(conn, path.relative_to(lib.root).as_posix(), provider_id, frame_no, box):
                        if name is not None:
                            teach.add_examples(conn, [r["id"]], name=name)
                        elif r["name"] and was and teach.name_key(r["name"]) == teach.name_key(was):
                            teach.not_person(conn, [r["id"]])
            finally:
                conn.close()
        except Exception:  # offline or busy: the answer is saved where it was given
            logger.warning("correction not carried to %s", lib.name, exc_info=True)


def _spread_here(conn: sqlite3.Connection, root: Path, seen: list[tuple], name: str | None,
                 done: list[int]) -> None:
    """`_spread` for the one index: a file has one record however many registered folders hold
    it, so the other faces at the same spot are found through this connection. Opening every
    folder that holds the file only to answer again doubled the wait of each name (2026-12-14)."""
    for path, provider_id, frame_no, box, was in seen:
        for r in _same_faces(conn, path.relative_to(root).as_posix(), provider_id, frame_no, box):
            if r["id"] in done:
                continue
            if name is not None:
                teach.add_examples(conn, [r["id"]], name=name)
            elif r["name"] and was and teach.name_key(r["name"]) == teach.name_key(was):
                teach.not_person(conn, [r["id"]])


def name_faces(registry, library_id: str, conn: sqlite3.Connection, face_ids: list[int], *,
               person_id: int | None = None, name: str | None = None) -> int:
    root = Path(registry.get(library_id).path)
    seen = _seen(conn, root, face_ids)
    person_id = teach.add_examples(conn, face_ids, person_id=person_id, name=name)
    given = conn.execute("SELECT name FROM main.persons WHERE id = ?", (person_id,)).fetchone()
    if given is not None and given["name"]:
        if reads_unified():
            _spread_here(conn, root, seen, given["name"], face_ids)
        else:
            _spread(registry, library_id, seen, given["name"])
    return person_id


def not_them(registry, library_id: str, conn: sqlite3.Connection, face_ids: list[int]) -> list[int]:
    root = Path(registry.get(library_id).path)
    seen = _seen(conn, root, face_ids)
    changed = teach.not_person(conn, face_ids)
    if reads_unified():
        _spread_here(conn, root, seen, None, face_ids)
    else:
        _spread(registry, library_id, seen, None)
    return changed
