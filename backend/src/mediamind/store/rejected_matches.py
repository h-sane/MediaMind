"""Durable "No" answers from review: this face (in this file's content) is not this person.

Keyed by content hash + provider + bbox, matched by IoU like face_assignments, because a
rescan recreates every faces row and a decision stored against a faces.id is lost with it.
"""

from __future__ import annotations

import json
import sqlite3
import time

from mediamind.store.face_assignments import ASSIGNMENT_IOU_THRESHOLD, BBox, same_frame
from mediamind.store.rejected_faces import _iou


def same_face(a: BBox, a_frame: int | None, b: BBox, b_frame: int | None) -> bool:
    return same_frame(a_frame, b_frame) and _iou(a, b) >= ASSIGNMENT_IOU_THRESHOLD


def record(conn: sqlite3.Connection, content_hash: str, provider_id: str, bbox: BBox, person_id: int,
           frame_no: int | None = None) -> None:
    conn.execute(
        """INSERT INTO main.rejected_matches
             (content_hash, provider_id, bbox_x1, bbox_y1, bbox_x2, bbox_y2, person_id, created_at, frame_no)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (content_hash, provider_id, *bbox, person_id, time.time(), frame_no),
    )


def forget(conn: sqlite3.Connection, content_hash: str, provider_id: str, bbox: BBox, person_id: int,
           frame_no: int | None = None) -> None:
    """The user now says it IS this person: take back an earlier No."""
    for r in conn.execute(
        # The table itself: in the app-wide index the folder's view lists the folder's people on
        # every query, and this asks about one person already.
        "SELECT id, bbox_x1, bbox_y1, bbox_x2, bbox_y2, frame_no FROM main.rejected_matches"
        " WHERE content_hash = ? AND provider_id = ? AND person_id = ?",
        (content_hash, provider_id, person_id),
    ).fetchall():
        box = (r["bbox_x1"], r["bbox_y1"], r["bbox_x2"], r["bbox_y2"])
        if same_face(box, r["frame_no"], bbox, frame_no):
            conn.execute("DELETE FROM main.rejected_matches WHERE id = ?", (r["id"],))


def load(conn: sqlite3.Connection, provider_id: str) -> dict[str, list[tuple[BBox, int, int | None]]]:
    """Every durable No for a provider, by content hash: [(bbox, person_id, frame_no)]."""
    out: dict[str, list[tuple[BBox, int, int | None]]] = {}
    for r in conn.execute(
        "SELECT content_hash, bbox_x1, bbox_y1, bbox_x2, bbox_y2, person_id, frame_no FROM rejected_matches"
        " WHERE provider_id = ?",
        (provider_id,),
    ):
        out.setdefault(r["content_hash"], []).append(((r["bbox_x1"], r["bbox_y1"], r["bbox_x2"], r["bbox_y2"]), r["person_id"], r["frame_no"]))
    return out


def load_for(conn: sqlite3.Connection, provider_id: str,
             content_hashes) -> dict[str, list[tuple[BBox, int, int | None]]]:
    """`load` for these contents only: what one answer needs. Reading every No of the app took
    most of a second per answer on a big index. From the table itself, as `forget` does: a No
    is about one person, so the folder's view (which lists the folder's people again on every
    query) gives the same answers for anyone who can be in these files."""
    hashes = sorted({h for h in content_hashes if h})
    out: dict[str, list[tuple[BBox, int, int | None]]] = {}
    if not hashes:
        return out
    for r in conn.execute(
        "SELECT content_hash, bbox_x1, bbox_y1, bbox_x2, bbox_y2, person_id, frame_no FROM main.rejected_matches"
        " WHERE provider_id = ? AND content_hash IN (SELECT value FROM json_each(?))",
        (provider_id, json.dumps(hashes)),
    ):
        out.setdefault(r["content_hash"], []).append(((r["bbox_x1"], r["bbox_y1"], r["bbox_x2"], r["bbox_y2"]), r["person_id"], r["frame_no"]))
    return out


def is_rejected(loaded: dict[str, list[tuple[BBox, int, int | None]]], content_hash: str | None, bbox: BBox,
                person_id: int, frame_no: int | None = None) -> bool:
    return bool(content_hash) and any(
        pid == person_id and _iou(b, bbox) >= ASSIGNMENT_IOU_THRESHOLD and same_frame(f, frame_no)
        for b, pid, f in loaded.get(content_hash, [])
    )
