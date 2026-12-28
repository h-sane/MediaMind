"""Every distinct face in one file, for "People in this video" (Who's who, Suggestions)."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from pathlib import Path

from mediamind.core.faces.engine import DEFAULT_VIDEO_FRAMES
from mediamind.core.loaders import KEYFRAME_BASE
from mediamind.core.faces.teach import examples_among, name_key
from mediamind.store.db import open_library_db
from mediamind.store.file_lookup import newest_face_id_in
from mediamind.store.pending_repeats import SAME_FACE_SIM, _unit
from mediamind.store.strangers import strangers

# A face narrower than this share of its frame's largest face, or not among the
# frame's two largest, is treated as a background face (bystander, crowd).
BACKGROUND_WIDTH_RATIO = 0.5


def is_background(width: float, frame_widths: list[float]) -> bool:
    """`frame_widths`: every face width in that frame, widest first."""
    return width < BACKGROUND_WIDTH_RATIO * frame_widths[0] or (len(frame_widths) > 2 and width < frame_widths[1])


def video_position(frame_no: int) -> float:
    """Where in a video a sampled frame is, 0 (start) to 1 (end): frames are spread evenly.
    ponytail: a frame OpenCV failed to read shifts the later numbers by one sample, and a video
    that reports no length is sampled from its first 6000 frames only. Store the timestamp at
    scan time if either shows up."""
    return min(1.0, (frame_no % KEYFRAME_BASE) / (DEFAULT_VIDEO_FRAMES - 1))


def faces_of_path(libraries, path: str) -> dict | None:
    """The same list for a file known only by its path, with the `library_id` its faces belong
    to. The innermost registered folder that has faces for it answers; None when none does."""
    target = Path(path)
    for lib in sorted(libraries, key=lambda lib: len(lib.path), reverse=True):
        if not target.is_relative_to(lib.path):
            continue
        conn = open_library_db(Path(lib.path))
        try:
            face_id = newest_face_id_in(conn, target.relative_to(lib.path).as_posix())
            if face_id is not None:
                return {"library_id": lib.id, **faces_in_file(conn, face_id)}
        finally:
            conn.close()
    return None


def faces_in_file(conn: sqlite3.Connection, face_id: int) -> dict | None:
    """The faces of the file `face_id` is in, one entry per person: that face first, then the
    unnamed (those with an open question, `maybe`, before the others), then the named. A face joins the entry with its name that it looks like, so a
    wrongly named face stands apart and can be corrected; one the sort named never shares an
    entry with one the user named, so correcting it cannot undo their answer. Two faces of one frame are never the same entry. None for an unknown face."""
    # main.: the whole index's tables, read by key, once the file is known to be in this folder
    # (its view of files, one look-up). The folder's views of faces and people would list the
    # folder's files and people again for each read (docs/WHOS_WHO_SPEED.md).
    asked = conn.execute(
        "SELECT f.file_id, f.provider_id, fi.kind FROM main.faces f JOIN main.files fi ON fi.id = f.file_id"
        " WHERE f.id = ?", (face_id,)).fetchone()
    if asked is None or conn.execute("SELECT 1 FROM files WHERE id = ?", (asked["file_id"],)).fetchone() is None:
        return None
    rows = conn.execute(
        """SELECT f.id, f.frame_no, f.bbox_x2 - f.bbox_x1 AS w, f.embedding, f.person_id, p.name,
                  f.bbox_x1, f.bbox_y1, f.bbox_x2, f.bbox_y2, fi.content_hash
           FROM main.faces f JOIN main.files fi ON fi.id = f.file_id LEFT JOIN main.persons p ON p.id = f.person_id
           WHERE f.file_id = ? AND f.provider_id = ?""", (asked["file_id"], asked["provider_id"])).fetchall()
    # This file's answers only: every answer of the folder took a quarter of a second on a big index.
    confirmed = {e.face_id for e in examples_among(conn, asked["provider_id"], rows)}
    widths: dict[int, list[float]] = defaultdict(list)
    for r in rows:
        widths[r["frame_no"]].append(r["w"])
    for w in widths.values():
        w.sort(reverse=True)

    # The open "is this X?" of a face without a name. Nobody already in the same frame: the closest
    # people (api/routes/teach_pick.py) leave out exactly those too, and the person asked about.
    maybe: dict[int, sqlite3.Row] = {}
    in_frame = {(r["frame_no"], r["person_id"]) for r in rows if r["name"]}
    frame_of = {r["id"]: r["frame_no"] for r in rows if not r["name"]}
    for q in conn.execute(
            """SELECT q.face_id, q.person_id, q.confidence, p.name FROM main.faces f
               JOIN main.pending_matches q ON q.face_id = f.id JOIN main.persons p ON p.id = q.person_id
               WHERE f.file_id = ? AND q.decision IS NULL AND p.name IS NOT NULL AND p.name != ''
               ORDER BY q.confidence""", (asked["file_id"],)):
        if q["face_id"] in frame_of and (frame_of[q["face_id"]], q["person_id"]) not in in_frame:
            maybe[q["face_id"]] = q
    for passing in strangers(conn, maybe):  # asked nowhere else either
        del maybe[passing]

    groups: list[dict] = []
    for r in sorted(rows, key=lambda r: (r["id"] != face_id, not r["name"], -r["w"])):
        name = name_key(r["name"]) if r["name"] else None
        mine = r["id"] in confirmed
        look = _unit(r["embedding"])
        best, best_score = None, SAME_FACE_SIM
        for g in groups:
            if r["frame_no"] in g["frames"] or (name and (name != g["key"] or mine != g["confirmed"])):
                continue
            score = max(float(look @ other) for other in g["looks"])
            if score >= best_score:
                best, best_score = g, score
        background = is_background(r["w"], widths[r["frame_no"]])
        if best is None:
            groups.append({"key": name, "looks": [look], "confirmed": mine, "frames": {r["frame_no"]}, "face_ids": [r["id"]],
                           "face": r, "background": background})
        else:
            best["looks"].append(look)
            best["frames"].add(r["frame_no"])
            best["face_ids"].append(r["id"])
            best["background"] = best["background"] and background

    def out(g: dict) -> dict:
        r = g["face"]
        # Of several frames, the surest question.
        q = max((maybe[i] for i in g["face_ids"] if i in maybe), key=lambda q: q["confidence"], default=None)
        return {"face_id": r["id"], "face_ids": g["face_ids"], "person_id": r["person_id"] if g["key"] else None,
                "name": r["name"] or None, "frame_no": r["frame_no"],
                "at": video_position(r["frame_no"]) if asked["kind"] == "video" else None,
                "background": g["background"], "asked": r["id"] == face_id,
                "maybe": {"person_id": q["person_id"], "name": q["name"]} if q else None}

    faces = sorted((out(g) for g in groups), key=lambda f: (
        not f["asked"], f["name"] is not None, f["maybe"] is None, f["background"]))
    return {"kind": asked["kind"], "faces": faces}
