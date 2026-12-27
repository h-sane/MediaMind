"""Durable per-face person assignments — survive the wholesale faces-row
rebuild every rescan does, so a confirmed face can never be un-named by
re-clustering (see `persist_face_scan` in store/persons.py).

Keyed by content_hash + provider_id + bbox (matched by IOU, not exact
equality, since re-detection rarely reproduces byte-identical coordinates)
— same instinct as rejected_face_regions/rejected_person_files.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass

from mediamind.store.rejected_faces import _iou
from mediamind.store.scoped import folder_of

BBox = tuple[float, float, float, float]

# Stricter than IOU_REJECT_THRESHOLD (0.3) — a wrong "same face" match here
# would misattach a different face's identity, not just miss a rejection.
ASSIGNMENT_IOU_THRESHOLD = 0.5


@dataclass(frozen=True)
class Assignment:
    id: int
    person_id: int
    bbox: BBox
    source: str  # 'cluster' | 'user'
    frame_no: int | None = None  # which sampled video frame; None = not known, matches any
    learn: bool = True  # False: the user named it and does not want it used as an example


def same_frame(a: int | None, b: int | None) -> bool:
    """Two people can stand in one spot at different moments of a video, so a record about a
    face only applies to its own sampled frame."""
    return a is None or b is None or a == b


def assignments_for(conn: sqlite3.Connection, content_hash: str, provider_id: str) -> list[Assignment]:
    """All durable assignments recorded for one file's content, for one provider."""
    # The app-wide index has a view made for this lookup (store/unified_views.py).
    table = "face_assignments_of_content" if folder_of(conn) else "face_assignments"
    rows = conn.execute(
        "SELECT id, person_id, bbox_x1, bbox_y1, bbox_x2, bbox_y2, source, frame_no, learn"
        f" FROM {table} WHERE content_hash = ? AND provider_id = ?",
        (content_hash, provider_id),
    ).fetchall()
    return [
        Assignment(
            id=r["id"],
            person_id=r["person_id"],
            bbox=(r["bbox_x1"], r["bbox_y1"], r["bbox_x2"], r["bbox_y2"]),
            source=r["source"],
            frame_no=r["frame_no"],
            learn=bool(r["learn"]),
        )
        for r in rows
    ]


class Recorded:
    """What is recorded for many files' contents, read once and kept up to date with what is written
    through it. A sort records every face it files: asking the index about each one's file was
    30,000 questions for 47,000 faces. For one connection's write transaction: nobody else may
    write meanwhile."""

    def __init__(self, conn: sqlite3.Connection, provider_id: str, content_hashes, here: set[int] | None = None) -> None:
        self._conn, self._provider = conn, provider_id
        # The folder's people. Listing them reads every face of the folder, so a caller that
        # writes in batches hands the same set to each.
        self.here = {r[0] for r in conn.execute("SELECT id FROM persons")} if here is None else here
        self._by_hash: dict[str, list[Assignment]] = {}
        # From the table itself, with the folder's people read once above: its view lists them again.
        for r in conn.execute(
            "SELECT id, person_id, bbox_x1, bbox_y1, bbox_x2, bbox_y2, source, frame_no, learn, content_hash"
            " FROM main.face_assignments WHERE provider_id = ?"
            " AND content_hash IN (SELECT value FROM json_each(?)) ORDER BY id",
            (provider_id, json.dumps(sorted({h for h in content_hashes if h}))),
        ):
            self._by_hash.setdefault(r["content_hash"], []).append(Assignment(
                id=r["id"], person_id=r["person_id"], source=r["source"], frame_no=r["frame_no"], learn=bool(r["learn"]),
                bbox=(r["bbox_x1"], r["bbox_y1"], r["bbox_x2"], r["bbox_y2"])))

    def has(self, content_hash: str, bbox: BBox, person_id: int, source: str, frame_no: int | None) -> bool:
        """Whether `record` would find nothing to write."""
        prior = find_assignment([a for a in self._by_hash.get(content_hash, ()) if a.person_id in self.here or a.person_id == person_id],
                                bbox, frame_no)
        return prior is not None and (prior.source == "user" and source != "user" or (
            prior.person_id, prior.source, tuple(prior.bbox), prior.frame_no) == (person_id, source, tuple(bbox), frame_no))

    def record(self, content_hash: str, bbox: BBox, person_id: int, source: str, frame_no: int | None) -> None:
        """`record_assignment` for a face that is already on this person."""
        self.here.add(person_id)
        rows = self._by_hash.setdefault(content_hash, [])
        seen = [a for a in rows if a.person_id in self.here]
        written = record_assignment(self._conn, content_hash, self._provider, bbox, person_id, source, seen, frame_no)
        if written is not None:
            new, replaced = written
            self._by_hash[content_hash] = [a for a in rows if a.id != replaced] + [new]

    def dropped(self, content_hash: str, person_id: int, frame_no: int | None) -> None:
        """`face_writes.drop_cluster_assignments` was called for these."""
        self._by_hash[content_hash] = [
            a for a in self._by_hash.get(content_hash, ())
            if a.person_id != person_id or a.source != "cluster" or a.frame_no not in (None, frame_no)]


def user_assignments_in(conn: sqlite3.Connection, provider_id: str, content_hashes) -> dict[str, list[Assignment]]:
    """The user's answers recorded for these contents, by content hash: what one answer needs
    (teach.examples_among). From the table itself: the folder's view of the app-wide index lists
    the folder's people again on every query, and the caller matches each answer to a face of
    these files, whose person is in the folder anyway."""
    hashes = sorted({h for h in content_hashes if h})
    out: dict[str, list[Assignment]] = {}
    if not hashes:
        return out
    for r in conn.execute(
        "SELECT id, person_id, bbox_x1, bbox_y1, bbox_x2, bbox_y2, source, frame_no, learn, content_hash"
        " FROM main.face_assignments WHERE provider_id = ? AND source = 'user'"
        " AND content_hash IN (SELECT value FROM json_each(?))",
        (provider_id, json.dumps(hashes)),
    ):
        out.setdefault(r["content_hash"], []).append(Assignment(
            id=r["id"], person_id=r["person_id"], source=r["source"], frame_no=r["frame_no"], learn=bool(r["learn"]),
            bbox=(r["bbox_x1"], r["bbox_y1"], r["bbox_x2"], r["bbox_y2"])))
    return out


def set_learn(conn: sqlite3.Connection, assignment_ids: list[int], learn: bool) -> None:
    """Whether the matching may use these answered faces as examples. The names stay either way."""
    conn.executemany("UPDATE main.face_assignments SET learn = ? WHERE id = ?", [(int(learn), i) for i in assignment_ids])


def find_assignment(assignments: list[Assignment], bbox: BBox, frame_no: int | None = None) -> Assignment | None:
    """Best IOU match for this bbox among a file's existing assignments, if any clears the bar."""
    best: Assignment | None = None
    best_iou = ASSIGNMENT_IOU_THRESHOLD
    for a in assignments:
        score = _iou(a.bbox, bbox)
        if score >= best_iou and same_frame(a.frame_no, frame_no):
            best_iou = score
            best = a
    return best


def record_assignment(
    conn: sqlite3.Connection,
    content_hash: str,
    provider_id: str,
    bbox: BBox,
    person_id: int,
    source: str,
    existing: list[Assignment] | None = None,
    frame_no: int | None = None,
) -> tuple[Assignment, int | None] | None:
    """Durably record that this face region belongs to this person. Returns the record made and the
    id of the one it replaced, or None when nothing had to be written.

    Replaces any prior assignment for the same face region (by IOU), so a
    face can be reassigned (e.g. a later merge or "not this person" action)
    without leaving stale duplicate rows behind. A face the user does not want used as an example
    stays that way while it is the same person's.
    """
    existing = existing if existing is not None else assignments_for(conn, content_hash, provider_id)
    prior = find_assignment(existing, bbox, frame_no)
    if prior is not None:
        if prior.source == "user" and source != "user":
            return None  # a machine's match never replaces the user's answer
        if (prior.person_id, prior.source, tuple(prior.bbox), prior.frame_no) == (person_id, source, tuple(bbox), frame_no):
            return None  # already recorded: every re-sort used to rewrite each face's row under the write lock
        conn.execute("DELETE FROM main.face_assignments WHERE id = ?", (prior.id,))
    learn = prior is None or prior.person_id != person_id or prior.learn
    made = conn.execute(
        """
        INSERT INTO main.face_assignments
          (content_hash, provider_id, bbox_x1, bbox_y1, bbox_x2, bbox_y2, person_id, source, created_at, frame_no, learn)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (content_hash, provider_id, *bbox, person_id, source, time.time(), frame_no, int(learn)),
    ).lastrowid
    return (Assignment(made, person_id, tuple(bbox), source, frame_no, learn), prior.id if prior is not None else None)


def clear_for_person(conn: sqlite3.Connection, content_hash: str, provider_id: str, person_id: int) -> None:
    """Undo a durable assignment to this person for this file's content —
    used when a user explicitly says a file isn't this person after all
    (see rejected_persons.reject_person_files)."""
    conn.execute(
        "DELETE FROM main.face_assignments WHERE content_hash = ? AND provider_id = ? AND person_id = ?",
        (content_hash, provider_id, person_id),
    )


def repoint_person(conn: sqlite3.Connection, source_person_id: int, target_person_id: int) -> None:
    """Move a person's assignments to another person (used by merge_persons,
    called before the source person row is deleted — its ON DELETE CASCADE
    would otherwise silently drop these along with it)."""
    conn.execute(
        "UPDATE main.face_assignments SET person_id = ? WHERE person_id = ?",
        (target_person_id, source_person_id),
    )


def person_is_referenced(conn: sqlite3.Connection, person_id: int) -> bool:
    """True if a folder binding, a route choice, or an explicit user action
    depends on this person surviving. persist_face_scan must never delete a
    person these point to, even if it's unnamed and no cluster matched it
    this particular rescan.

    Deliberately excludes plain `source='cluster'` assignments: those are
    automatic bookkeeping, not something a human did — an unnamed person
    whose photos simply vanish from later scans should still be garbage
    collected, or every stray auto-detected face would pin a "Person_NNN"
    ghost in the database forever.
    """
    if conn.execute(
        "SELECT 1 FROM face_assignments WHERE person_id = ? AND source = 'user' LIMIT 1", (person_id,)
    ).fetchone():
        return True
    for table in ("folder_binding_members", "route_choices"):
        if conn.execute(f"SELECT 1 FROM {table} WHERE person_id = ? LIMIT 1", (person_id,)).fetchone():
            return True
    return False
