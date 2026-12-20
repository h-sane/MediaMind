"""Schema v18: tie each name, "No" and ignore about a face to its sampled video frame.

Records written before v18 hold only a box, which also covers whoever else stands in that spot
at another moment of a video. The box is the recorded face's own, so the closest cached face is
the one meant; other covered faces keep the record only when they look like that same person.
Nothing is deleted: rows gain a frame number, and extra frames get copies.
"""

from __future__ import annotations

import logging
import sqlite3

from mediamind.store.face_assignments import ASSIGNMENT_IOU_THRESHOLD
from mediamind.store.pending_repeats import SAME_FACE_SIM, _unit
from mediamind.store.rejected_faces import IOU_REJECT_THRESHOLD, _iou

logger = logging.getLogger("mediamind.store")

_TABLES = (("face_assignments", ASSIGNMENT_IOU_THRESHOLD), ("rejected_matches", ASSIGNMENT_IOU_THRESHOLD),
           ("rejected_face_regions", IOU_REJECT_THRESHOLD))


def _box(r) -> tuple[float, float, float, float]:
    return (r["bbox_x1"], r["bbox_y1"], r["bbox_x2"], r["bbox_y2"])


_looked: dict[tuple, tuple] = {}


def migrate(conn: sqlite3.Connection) -> None:
    for table, threshold in _TABLES:
        if "frame_no" not in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN frame_no INTEGER")
        # Sorting asks before every batch: the same records without a frame were looked at already.
        seen_rows = conn.execute(f"SELECT COUNT(*), MAX(id) FROM {table} WHERE frame_no IS NULL").fetchone()
        key = (conn.execute("PRAGMA database_list").fetchone()[2], getattr(conn, "folder_id", None), table)
        if _looked.get(key) == tuple(seen_rows):
            continue
        tied = copied = dropped = 0
        for row in conn.execute(f"SELECT * FROM {table} WHERE frame_no IS NULL").fetchall():
            faces = conn.execute(
                "SELECT frame_no, vector, bbox_x1, bbox_y1, bbox_x2, bbox_y2 FROM embeddings"
                " WHERE content_hash = ? AND provider_id = ? AND dim > 0 AND bbox_x1 IS NOT NULL",
                (row["content_hash"], row["provider_id"])).fetchall()
            if len({f["frame_no"] for f in faces}) < 2:
                continue  # a photo, or one frame with faces: nothing else it could cover
            covered = [f for f in faces if _iou(_box(row), _box(f)) >= threshold]
            if not covered:
                continue
            anchor = max(covered, key=lambda f: _iou(_box(row), _box(f)))
            conn.execute(f"UPDATE {table} SET frame_no = ? WHERE id = ?", (anchor["frame_no"], row["id"]))
            tied += 1
            seen = {anchor["frame_no"]}
            look = _unit(anchor["vector"])
            for f in covered:
                if f["frame_no"] in seen:
                    continue
                if float(look @ _unit(f["vector"])) < SAME_FACE_SIM:
                    dropped += 1
                    continue
                seen.add(f["frame_no"])
                copy = {k: row[k] for k in row.keys() if k != "id"}
                copy.update(frame_no=f["frame_no"], bbox_x1=f["bbox_x1"], bbox_y1=f["bbox_y1"],
                            bbox_x2=f["bbox_x2"], bbox_y2=f["bbox_y2"])
                conn.execute(f"INSERT INTO {table} ({', '.join(copy)}) VALUES ({', '.join('?' * len(copy))})",
                             tuple(copy.values()))
                copied += 1
        _looked[key] = tuple(conn.execute(f"SELECT COUNT(*), MAX(id) FROM {table} WHERE frame_no IS NULL").fetchone())
        if tied:
            logger.info("%s: %d records tied to a video frame, %d more frames of the same face,"
                        " %d other faces no longer covered", table, tied, copied, dropped)
    conn.commit()
