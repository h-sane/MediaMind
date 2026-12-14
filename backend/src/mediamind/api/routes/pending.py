"""Pending face-match review: list unresolved matches and record decisions.

Pending matches are created during face scans when a face's best-matching
person clears SUGGEST_MATCH_THRESHOLD but not the higher AUTO_MATCH_THRESHOLD
(`store.persons.gate_face_match`), in a file that hasn't been scanned before.
The user reviews each suggestion and either confirms (face gets assigned to
the person), reassigns it to a different person, or rejects (face keeps
whatever identity it already had — see `gate_face_match`'s docstring).

Repeats are folded (`store.pending_repeats`): the same person's face in several frames of
one video, or in copies of one file, is listed once, and a decision on it applies to all.

Routes:
  GET  /v1/libraries/{id}/pending               -> list[PendingMatchOut]
  POST /v1/libraries/{id}/pending/decisions     -> {updated: int}
"""

from __future__ import annotations

import json
import logging
import time

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from mediamind.api.models import PendingDecisionsIn, PendingMatchOut
from mediamind.core import face_pictures
from mediamind.core import whos_who_cache as ww
from mediamind.core.faces import teach
from mediamind.core.libraries import LibraryRegistry
from mediamind.store import face_assignments, face_writes, rejected_matches, route_writes
from mediamind.store.bindings import placement_confirmed_pending_ids
from mediamind.store.db import open_library_db
from mediamind.store.pending_repeats import open_folded

logger = logging.getLogger(__name__)

router = APIRouter(tags=["pending"])


def _registry(request: Request) -> LibraryRegistry:
    return request.app.state.registry


def _get_library_root(request: Request, library_id: str) -> Path:
    lib = _registry(request).get(library_id)
    if lib is None:
        raise HTTPException(status_code=404, detail="Unknown library")
    return Path(lib.path)


def _open_db(library_root: Path):
    return open_library_db(library_root)


def _folded(library_root: Path) -> dict[int, list[int]]:
    """`open_folded` of the folder, kept until the index changes and worked out again in the
    background after each answer (whos_who_cache): it reads every open question's face, a third
    of a second at 20,000 files, which the next list would otherwise wait for. Not to be changed."""
    def make() -> dict[int, list[int]]:
        conn = _open_db(library_root)
        try:
            return open_folded(conn)
        finally:
            conn.close()

    return ww.memo(("folded", str(library_root)), make, warm=True)


# Suggestions asks about what the watcher picked up in the last two weeks.
ARRIVAL_WINDOW_SECONDS = 14 * 24 * 3600


@router.get("/libraries/{library_id}/pending", response_model=list[PendingMatchOut])
def list_pending(library_id: str, request: Request, arrived: bool = False):
    """Return all pending matches that haven't been decided yet, highest confidence first.
    With `arrived`, only those in files the folder watcher picked up recently (Suggestions);
    a scan's questions are answered in Who's who."""
    root = _get_library_root(request, library_id)
    def make() -> list[PendingMatchOut]:
        out = pending_matches(root, arrived)
        if not arrived:  # Who's who's review asks them in this order: its pictures are made ahead
            face_pictures.remember_queue(library_id, [(m.face_id, m.person_id) for m in out])
        return out

    return ww.answer(library_id, ("pending", arrived), make, _PENDING_JSON)


_PENDING_JSON = ww.model_json(list[PendingMatchOut])


def pending_matches(library_root: Path, arrived: bool) -> list[PendingMatchOut]:
    conn = _open_db(library_root)
    try:
        rows = conn.execute(
            """
            SELECT pm.id, pm.face_id, pm.person_id, pm.confidence,
                   p.auto_label, p.name, fi.path, fi.kind
            FROM pending_matches pm
            JOIN persons p ON p.id = pm.person_id
            JOIN faces f ON f.id = pm.face_id
            JOIN files fi ON fi.id = f.file_id
            WHERE pm.decision IS NULL
              AND (? = 0 OR fi.path IN (SELECT path FROM watch_arrivals WHERE arrived_at > ?))
            ORDER BY pm.confidence DESC
            """,
            (1 if arrived else 0, time.time() - ARRIVAL_WINDOW_SECONDS),
        ).fetchall()
        # ADR-0010: a file inside a person's bound folder is confirmed by
        # placement, so drop any pending match for that folder's own person.
        suppressed = placement_confirmed_pending_ids(conn)
        folded = _folded(library_root)
        face_of = {r["id"]: r["face_id"] for r in rows}
    finally:
        conn.close()

    out = [
        PendingMatchOut(
            id=r["id"],
            face_id=r["face_id"],
            person_id=r["person_id"],
            person_name=r["name"] or r["auto_label"],
            confidence=r["confidence"],
            path=r["path"],
            abs_path=str(library_root / r["path"]),
            kind=r["kind"],
            folded_face_ids=[face_of[i] for i in folded[r["id"]] if i in face_of],
        )
        for r in rows
        if r["id"] not in suppressed and r["id"] in folded
    ]
    return out


@router.post("/libraries/{library_id}/pending/decisions")
def decide_pending(library_id: str, body: PendingDecisionsIn, request: Request):
    """Confirm or reject a batch of pending face matches.

    confirmed → assigns the face to the suggested person, or to
                `reassign_to_person_id` if given (the swipe-review "this is a
                different person" action) — either way, UPDATE faces SET person_id.
    rejected  → face keeps whatever person_id it already had (its own cluster
                identity, if any) — the suggestion is simply dismissed.
    """
    if not body.decisions:
        return {"updated": 0}

    for item in body.decisions:
        if item.decision not in ("confirmed", "rejected"):
            raise HTTPException(
                status_code=422,
                detail=f"Invalid decision '{item.decision}' — must be 'confirmed' or 'rejected'",
            )

    library_root = _get_library_root(request, library_id)
    conn = _open_db(library_root)
    try:
        updated = 0
        # Folding never looks across people, so only the asked people's questions are needed.
        people = {item.person_id for item in body.decisions if item.person_id is not None}
        people |= {r["person_id"] for r in conn.execute(
            "SELECT person_id FROM pending_matches WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps([item.pending_id for item in body.decisions]),))}
        folded = open_folded(conn, people)
        confirmed: dict[str, set[int]] = {}  # provider -> faces given a Yes
        for item in body.decisions:
            questions = _questions_answered(conn, item, folded)
            if not questions:
                # The app shows "not saved" for this (updated 0); the log says which one.
                logger.warning("answer settled nothing: question %s (face %s, person %s) is gone",
                               item.pending_id, item.face_id, item.person_id)
            for q in questions:
                if item.decision == "confirmed":
                    confirmed.setdefault(q["provider_id"], set()).add(q["face_id"])
                target = item.reassign_to_person_id
                # A name picked from people in any folder: that person here, made if they're new here.
                if item.decision == "confirmed" and item.reassign_to_name and item.reassign_to_name.strip():
                    target = teach._ensure_person(conn, q["provider_id"], item.reassign_to_name)
                _apply(conn, q, item.decision, target)
                updated += 1
        # A Yes settles who is in the file, so its other faces can follow at once.
        for provider_id, face_ids in confirmed.items():
            marks = ",".join("?" * len(face_ids))
            teach.link_files(conn, provider_id, {r["file_id"] for r in conn.execute(
                f"SELECT file_id FROM faces WHERE id IN ({marks})", list(face_ids))})
        conn.commit()
    finally:
        conn.close()

    return {"updated": updated}


_QUESTION = """
    SELECT pm.id, pm.face_id, pm.person_id, f.provider_id,
           f.frame_no, f.bbox_x1, f.bbox_y1, f.bbox_x2, f.bbox_y2, fi.content_hash
    FROM pending_matches pm
    JOIN faces f ON f.id = pm.face_id
    JOIN files fi ON fi.id = f.file_id
"""


def _questions_answered(conn, item, folded: dict[int, list[int]]) -> list:
    """The open questions one answer settles: the one asked and the frames folded into it.

    A re-sort replaces every open question with a new id while the queue on screen still holds
    the old ones, and SQLite can hand an old id to another face's question. So when the client
    says which face and person it asked about, the answer goes to that face's open question for
    that person, or straight to the face when the re-sort no longer asks about it."""
    q = conn.execute(_QUESTION + "WHERE pm.id = ?", (item.pending_id,)).fetchone()
    if q is not None and ((item.face_id is not None and q["face_id"] != item.face_id)
                          or (item.person_id is not None and q["person_id"] != item.person_id)):
        q = None
    if q is None and item.face_id is not None and item.person_id is not None:
        q = conn.execute(_QUESTION + "WHERE pm.face_id = ? AND pm.person_id = ? AND pm.decision IS NULL",
                         (item.face_id, item.person_id)).fetchone()
        if q is None:
            face = conn.execute(
                """SELECT NULL AS id, f.id AS face_id, ? AS person_id, f.provider_id,
                          f.frame_no, f.bbox_x1, f.bbox_y1, f.bbox_x2, f.bbox_y2, fi.content_hash
                   FROM faces f JOIN files fi ON fi.id = f.file_id WHERE f.id = ?""",
                (item.person_id, item.face_id)).fetchone()
            return [face] if face is not None else []
    if q is None:
        return []  # already decided or doesn't exist
    rest = [conn.execute(_QUESTION + "WHERE pm.id = ? AND pm.decision IS NULL", (pid,)).fetchone()
            for pid in folded.get(q["id"], [])]
    return [q, *(r for r in rest if r is not None)]


def _apply(conn, q, decision: str, reassign_to: int | None) -> None:
    """confirmed: the face is the suggested person, or `reassign_to`. rejected: it isn't the
    suggested person. Both are kept by content (survive rescans), not by faces.id."""
    bbox = (q["bbox_x1"], q["bbox_y1"], q["bbox_x2"], q["bbox_y2"])
    if decision == "confirmed":
        target = reassign_to or q["person_id"]
        face_writes.set_face_person(conn, q["face_id"], target)
        # Durably record it — a user-confirmed match must never be
        # un-named by re-clustering on a later rescan.
        if q["content_hash"]:
            face_assignments.record_assignment(conn, q["content_hash"], q["provider_id"], bbox, target, source="user",
                                               frame_no=q["frame_no"])
            # "It's someone else" is also a No to the suggested person, so the file's
            # other frames aren't asked about them again (store.pending_repeats).
            if target != q["person_id"]:
                rejected_matches.record(conn, q["content_hash"], q["provider_id"], bbox, q["person_id"], q["frame_no"])
    elif q["content_hash"]:
        rejected_matches.record(conn, q["content_hash"], q["provider_id"], bbox, q["person_id"], q["frame_no"])
    if q["id"] is not None:
        route_writes.set_pending_decision(conn, q["id"], decision)
