"""Which review questions are asked: one per file and person, never one already answered.

Every open pending match is checked against the user's durable answers first. It is not asked if:
  - that face already has a name, whoever's: naming it was the answer, and a wrong name is
    corrected on the face itself (2026-12-25: "is this Maple?" under a face already named Maple);
  - that face already has a user answer (face_assignments, source 'user');
  - the same file content was already confirmed for that person (a Yes on one face of a video
    settles the video for that person; its other frames add nothing the user needs to answer);
  - the user said No (or ignored a face) for that person anywhere in the same file content
    (rejected_matches, which survives rescans). Asking the next frame after a No read as the
    same question again (2026-09-27); a second real face of that person in the file is the
    rarer loss. "It's someone else" and naming the face as someone new record that No too
    (2026-10-04: the video's other frames kept coming back as the first suggestion);
  - the file already has a face of that person, put there by the sort or by the user: the
    file is theirs whatever this frame shows (2026-10-12: a third of the queue was "Maple?" on
    videos already filed under Maple, one sure frame matched and a blurry one asked);
  - the face is the same frame (cosine >= SAME_FRAME_SIM) as a face of a file already
    settled for that person (above): a re-saved copy of the clip, a few bytes apart and so
    with another content hash, inherits the answer.
  - it is a weak guess about someone the user keeps removing (store/strangers.py).
Answers are keyed by content hash (+ bbox), so all of this survives rescans and rebuilds.

The rest are bucketed by file content and suggested person, and one question per bucket is
shown: the most confident. Faces in the bucket that look like the same individual (cosine >=
SAME_FACE_SIM to it) are folded into it and decided with it. Any answer to it settles the
bucket. Buckets of one person whose questions show the same frame (re-saved copies of one
clip) are one question too, and its answer lands in every copy.

SAME_FACE_SIM comes from the bands library (2026-09-27): 99.9% of pairs of different named
people score <= 0.44, so 0.45 folds frames of one person without folding lookalikes.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict

import numpy as np

from mediamind.store.face_assignments import ASSIGNMENT_IOU_THRESHOLD, same_frame
from mediamind.store.scoped import folder_of
from mediamind.store.rejected_faces import _iou
from mediamind.store.strangers import strangers

SAME_FACE_SIM = 0.45

# The same frame, re-encoded or re-saved: two copies of one clip scored 1.00 in the bands
# library, while two different pictures of one person score 0.44 at the median (2026-10-12).
SAME_FRAME_SIM = 0.95

_ROWS = """
    SELECT pm.id, pm.face_id, pm.person_id, pm.confidence, f.embedding, f.provider_id,
           f.bbox_x1, f.bbox_y1, f.bbox_x2, f.bbox_y2, f.frame_no, fi.content_hash,
           COALESCE(fi.content_hash, 'file:' || fi.id) AS file_key
    FROM pending_matches pm
    JOIN faces f ON f.id = pm.face_id
    JOIN files fi ON fi.id = f.file_id
    WHERE pm.decision IS NULL
      AND NOT EXISTS (SELECT 1 FROM main.persons n WHERE n.id = f.person_id AND n.name IS NOT NULL)
"""


def _unit(blob: bytes) -> np.ndarray:
    v = np.frombuffer(blob, dtype=np.float32)
    n = np.linalg.norm(v)
    return v / n if n else v


def _bbox(r) -> tuple[float, float, float, float]:
    return (r["bbox_x1"], r["bbox_y1"], r["bbox_x2"], r["bbox_y2"])


def fold(rows: list[sqlite3.Row]) -> dict[int, list[int]]:
    """Map each question to ask (pending id) to the pending ids decided with it.

    `rows` need id, person_id, confidence, embedding and file_key. Ids that are folded into
    another one, or that wait behind it, do not appear as keys.
    """
    buckets: dict[tuple[str, int], list[sqlite3.Row]] = defaultdict(list)
    for r in rows:
        buckets[(r["file_key"], r["person_id"])].append(r)

    folded: dict[int, list[int]] = {}
    kept: dict[int, list[tuple[int, np.ndarray]]] = defaultdict(list)  # person -> (question, its face)
    for bucket in sorted(buckets.values(), key=lambda b: -max(r["confidence"] for r in b)):
        rep, *rest = sorted(bucket, key=lambda r: -r["confidence"])
        v = _unit(rep["embedding"])
        mine = [r["id"] for r in rest if float(v @ _unit(r["embedding"])) >= SAME_FACE_SIM]
        copy_of = next((q for q, w in kept[rep["person_id"]] if float(v @ w) >= SAME_FRAME_SIM), None)
        if copy_of is not None:
            folded[copy_of] += [rep["id"], *mine]
            continue
        folded[rep["id"]] = mine
        kept[rep["person_id"]].append((rep["id"], v))
    return folded


def _units(blobs: list[bytes]) -> np.ndarray:
    """Many embeddings as one matrix of unit rows (one numpy pass, not one per face)."""
    if not blobs:
        return np.zeros((0, 0), dtype=np.float32)
    m = np.frombuffer(b"".join(blobs), dtype=np.float32).reshape(len(blobs), -1)
    n = np.linalg.norm(m, axis=1, keepdims=True)
    n[n == 0] = 1.0
    return m / n


def _answered(conn: sqlite3.Connection, rows: list[sqlite3.Row]) -> set[int]:
    """Pending ids the user has in effect already answered (see the module docstring).

    Reads only what the open questions touch: their files' user answers, their people's No
    answers and their people's faces. Reading every answer and every face of the folder, and
    normalizing each face one by one, made each Yes and each refresh of the queue take more
    than a second in a large folder (2026-12-14). The base tables are read directly: in the
    one index the folder views would filter every row through the folder's people first.
    """
    if not rows:
        return set()
    hashes = sorted({r["content_hash"] for r in rows if r["content_hash"]})
    people = sorted({r["person_id"] for r in rows})
    a_table = "main.face_assignments" if folder_of(conn) else "face_assignments"
    r_table = "main.rejected_matches" if folder_of(conn) else "rejected_matches"

    user: dict[str, list] = defaultdict(list)
    for a in conn.execute(
        "SELECT content_hash, bbox_x1, bbox_y1, bbox_x2, bbox_y2, person_id, frame_no"
        f" FROM {a_table} WHERE source = 'user'"
        " AND content_hash IN (SELECT value FROM json_each(?))",
        (json.dumps(hashes),),
    ):
        user[a["content_hash"]].append(
            ((a["bbox_x1"], a["bbox_y1"], a["bbox_x2"], a["bbox_y2"]), a["person_id"], a["frame_no"]))
    said_no = {(a["content_hash"], a["person_id"]) for a in conn.execute(
        f"SELECT content_hash, person_id FROM {r_table}"
        " WHERE person_id IN (SELECT value FROM json_each(?))",
        (json.dumps(people),),
    )}

    done: set[int] = set()
    for r in rows:
        ch, bbox = r["content_hash"], _bbox(r)
        if not ch:
            continue
        answers = user.get(ch, [])
        if (any(pid == r["person_id"] for _, pid, _ in answers)
                or any(_iou(b, bbox) >= ASSIGNMENT_IOU_THRESHOLD and same_frame(f, r["frame_no"]) for b, _, f in answers)
                or (ch, r["person_id"]) in said_no):
            done.add(r["id"])

    # Files settled for a person: one of their faces is in it, or the user said No to them in it.
    no_hashes: dict[int, set[str]] = defaultdict(set)
    for ch, pid in said_no:
        no_hashes[pid].add(ch)
    all_no = sorted({ch for chs in no_hashes.values() for ch in chs})
    settled_files: set[tuple[str, int]] = set()
    owners: list[tuple[int | None, str | None]] = []
    blobs: list[bytes] = []
    faces_of = ("SELECT f.person_id, f.embedding, COALESCE(fi.content_hash, 'file:' || fi.id) AS file_key, fi.content_hash"
                " FROM faces f JOIN files fi ON fi.id = f.file_id WHERE f.embedding IS NOT NULL AND ")
    # Two reads, not one with OR: an OR across the two tables reads every face of the index.
    for f in conn.execute(
        faces_of + "f.person_id IN (SELECT value FROM json_each(?)) UNION ALL "
        + faces_of + "fi.content_hash IN (SELECT value FROM json_each(?))"
        " AND (f.person_id IS NULL OR f.person_id NOT IN (SELECT value FROM json_each(?)))",
        (json.dumps(people), json.dumps(all_no), json.dumps(people)),
    ):
        if f["person_id"] is not None:
            settled_files.add((f["file_key"], f["person_id"]))
        owners.append((f["person_id"], f["content_hash"]))
        blobs.append(f["embedding"])
    of_person: dict[int, list[int]] = defaultdict(list)
    of_hash: dict[str, list[int]] = defaultdict(list)
    for i, (owner, ch) in enumerate(owners):
        if owner is not None:
            of_person[owner].append(i)
        if ch:
            of_hash[ch].append(i)
    copies: dict[int, np.ndarray] = {}
    for pid in people:
        pick = set(of_person.get(pid, ()))
        for ch in no_hashes.get(pid, ()):
            pick.update(of_hash.get(ch, ()))
        if pick:
            copies[pid] = _units([blobs[i] for i in sorted(pick)])
    todo = [r for r in rows if r["id"] not in done]
    for r in todo:
        if (r["file_key"], r["person_id"]) in settled_files:
            done.add(r["id"])
    by_person: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for r in todo:
        if r["id"] not in done and r["person_id"] in copies:
            by_person[r["person_id"]].append(r)
    for pid, rs in by_person.items():
        sims = _units([r["embedding"] for r in rs]) @ copies[pid].T
        for r, best in zip(rs, sims.max(axis=1)):
            if float(best) >= SAME_FRAME_SIM:
                done.add(r["id"])
    return done


def open_folded(conn: sqlite3.Connection, people: set[int] | None = None) -> dict[int, list[int]]:
    """The questions to ask now, over every undecided pending match.

    With `people`, only the questions about those people: folding and the checks above never
    look across people, so this is exactly that part of the whole answer, made from a fraction
    of the rows (an answer needs only its own person's questions).
    """
    if people is None:
        rows = conn.execute(_ROWS).fetchall()
    else:
        rows = conn.execute(_ROWS + " AND pm.person_id IN (SELECT value FROM json_each(?))",
                            (json.dumps(sorted(people)),)).fetchall()
    done = _answered(conn, rows)
    rows = [r for r in rows if r["id"] not in done]
    passing = strangers(conn, [r["face_id"] for r in rows])
    return fold([r for r in rows if r["face_id"] not in passing])
