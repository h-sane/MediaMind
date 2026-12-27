"""What a sort of faces changes in the index, worked out before the index is locked.

One program at a time can write to the index, so whoever names a face waits while a sort saves. A
sort used to read, decide and write under that lock: 0.3 s on a quiet computer, 16 s on Windows
with other work going on, and every click made meanwhile waited it out. Now `plan` only reads,
`write` saves nothing but what differs, and a long save lets go of the lock every HOLD_S."""
from __future__ import annotations

import json
import logging
import sqlite3
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from mediamind.core.faces import classify as clf
from mediamind.store import face_assignments, face_writes, rejected_matches

logger = logging.getLogger("mediamind.core.faces.teach")

BATCH = 200  # faces checked and written together
HOLD_S = 0.25  # how long the index stays locked before others get a turn
GAP_S = 0.11  # a waiting connection looks again every 100 ms at the latest


def _bbox(r) -> tuple:
    return (r["bbox_x1"], r["bbox_y1"], r["bbox_x2"], r["bbox_y2"])


@dataclass
class Plan:
    provider_id: str
    faces: list = field(default_factory=list)  # (row, verdict): the faces something changes for
    stale: dict = field(default_factory=lambda: defaultdict(list))  # face id -> its questions that go
    scores: list = field(default_factory=list)  # (score, question id): asked already, scored anew
    centroids: dict = field(default_factory=dict)  # person key -> centroid that differs from the stored one
    taught: set = field(default_factory=set)
    people_here: set = field(default_factory=set)
    asked: int = 0  # questions that stay as they are


def _refused(rejected: set, said_no, r, person_id: int | None) -> bool:
    return person_id is not None and ((r["id"], person_id) in rejected or rejected_matches.is_rejected(
        said_no, r["content_hash"], _bbox(r), person_id, r["frame_no"]))


def plan(conn: sqlite3.Connection, provider_id: str, todo, verdicts, key_person: dict, examples: dict,
         rejected: set, said_no, only_file_ids: set[int] | None) -> Plan:
    """Compare the verdicts with what the index says. Reads only."""
    out = Plan(provider_id, taught=set(key_person.values()))
    recorded = face_assignments.Recorded(conn, provider_id, {r["content_hash"] for r in todo})
    out.people_here = recorded.here
    people = {r["id"]: r for r in conn.execute("SELECT id, name, centroid FROM main.persons")}
    named = {pid for pid, p in people.items() if p["name"]}  # only a named person is asked about
    questions: dict = defaultdict(list)
    for q in face_writes.open_questions(conn, provider_id, only_file_ids):
        questions[q["face_id"]].append(q)

    for r, v in zip(todo, verdicts):
        target = key_person.get(v.person) if v.decision in (clf.AUTO, clf.PENDING) else None
        refused = _refused(rejected, said_no, r, target)
        if v.decision == clf.AUTO and not refused:
            if target is None or r["person_id"] != target or (
                    r["content_hash"] and not recorded.has(r["content_hash"], _bbox(r), target, "cluster", r["frame_no"])):
                out.faces.append((r, v))
            continue
        changes = r["person_id"] is not None and (r["person_id"] in out.taught or r["person_id"] == target)
        if v.decision == clf.PENDING and not refused:
            same = next((q for q in questions.get(r["id"], ()) if q["person_id"] == target), None)
            if same is not None and target in named:
                questions[r["id"]].remove(same)  # what is left there goes
                out.asked += 1
                if same["confidence"] != v.score:
                    out.scores.append((v.score, same["id"]))
            elif target is None or target in named:
                changes = True
        if changes:
            out.faces.append((r, v))
    for face_id, asked in questions.items():
        if asked:
            out.stale[face_id] = [q["id"] for q in asked]

    for key, embeddings in examples.items():
        c = embeddings.mean(axis=0)
        c = (c / max(np.linalg.norm(c), 1e-12)).astype(np.float32).tobytes()
        pid = key_person.get(key)
        if pid is None or pid not in people or people[pid]["centroid"] != c:
            out.centroids[key] = c
    return out


def write(conn: sqlite3.Connection, plan: Plan, key_person: dict, person_for: Callable,
          answered_meanwhile: Callable) -> dict:
    """Save the plan and commit. The user may have answered some of these faces since they were read
    (a Yes, a No, a name): their answers are newer, so each batch looks again under the lock and
    leaves those faces alone. `person_for(key)` makes a person this folder does not have yet."""
    done = {"attached": 0, "pending": plan.asked, "detached": 0}
    mine = not conn.in_transaction  # a caller's own open write is never saved half way
    since, answered = 0.0, 0

    def lock() -> None:
        nonlocal since
        if conn.in_transaction:
            if mine and time.monotonic() - since > HOLD_S:
                conn.commit()
                time.sleep(GAP_S)
            else:
                return
        conn.execute("BEGIN IMMEDIATE")
        since = time.monotonic()

    in_plan = {r["id"] for r, _ in plan.faces}
    gone = [q for face_id, ids in plan.stale.items() if face_id not in in_plan for q in ids]
    for i in range(0, len(gone), BATCH):
        lock()
        face_writes.drop_questions(conn, gone[i:i + BATCH])
    for i in range(0, len(plan.scores), BATCH):
        lock()
        face_writes.set_question_scores(conn, plan.scores[i:i + BATCH])
    for i in range(0, len(plan.faces), BATCH):
        lock()
        answered += _write_batch(conn, plan, plan.faces[i:i + BATCH], person_for, answered_meanwhile, done)
    if answered:
        logger.warning("sort: %d faces were answered while the sort ran; their answers are kept", answered)
    new = [(key_person[key], c) for key, c in plan.centroids.items() if key in key_person]
    if new:
        lock()
        for pid, c in new:
            face_writes.set_person_centroid(conn, pid, c)
    conn.commit()
    return done


def _write_batch(conn: sqlite3.Connection, plan: Plan, batch: list, person_for, answered_meanwhile, done: dict) -> int:
    rows, provider_id = [r for r, _ in batch], plan.provider_id
    face_writes.drop_questions(conn, [q for r in rows for q in plan.stale.get(r["id"], ())])
    changed = answered_meanwhile(conn, provider_id, rows)
    batch = [(r, v) for r, v in batch if r["id"] not in changed]
    ids = json.dumps([r["id"] for r, _ in batch])
    rejected = {(r["face_id"], r["person_id"]) for r in conn.execute(
        "SELECT face_id, person_id FROM main.pending_matches WHERE decision = 'rejected'"
        " AND face_id IN (SELECT value FROM json_each(?))", (ids,))}
    hashes = {r["content_hash"] for r, _ in batch}
    said_no = rejected_matches.load_for(conn, provider_id, hashes)
    recorded = face_assignments.Recorded(conn, provider_id, hashes, plan.people_here)
    targets = {v.person: person_for(v.person) for _, v in batch if v.decision in (clf.AUTO, clf.PENDING)}
    alive = {r[0] for r in conn.execute("SELECT id FROM main.persons WHERE id IN (SELECT value FROM json_each(?))",
                                        (json.dumps(list(targets.values())),))}

    for r, v in batch:
        target = targets.get(v.person) if v.decision in (clf.AUTO, clf.PENDING) else None
        if target is not None and target not in alive:  # merged or removed since: the next sort knows
            continue
        refused = _refused(rejected, said_no, r, target)
        if v.decision == clf.AUTO and not refused:
            if r["person_id"] != target:
                face_writes.set_face_person(conn, r["id"], target)
                done["attached"] += 1
            if r["content_hash"]:
                recorded.record(r["content_hash"], _bbox(r), target, "cluster", r["frame_no"])
            continue
        if r["person_id"] is not None and (r["person_id"] in plan.taught or r["person_id"] == target):
            face_writes.set_face_person(conn, r["id"], None)
            if r["content_hash"]:
                face_writes.drop_cluster_assignments(conn, r["content_hash"], provider_id, r["person_id"], r["frame_no"])
                recorded.dropped(r["content_hash"], r["person_id"], r["frame_no"])
            done["detached"] += 1
        if v.decision == clf.PENDING and not refused and not face_writes.is_asked(conn, r["id"], target):
            done["pending"] += face_writes.add_pending_match(conn, r["id"], target, v.score)
    return len(changed)
