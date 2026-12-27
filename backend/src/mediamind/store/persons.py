"""Persist face-scan results: persons reconciliation + faces rows.

Single-responsibility: everything that touches `persons`, `faces`,
`pending_matches`, and related aggregation lives here.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass, field

import numpy as np

from mediamind.store import scoped
from mediamind.store import face_assignments, rejected_matches
from mediamind.store.embeddings import CachedFace
from mediamind.store.face_writes import (add_face, add_pending_match, add_person, delete_person,
                                           merge_person_folders,
    repoint_person_records, set_face_person, set_person_centroid,
                                           set_person_fact)
from mediamind.store.file_lookup import file_id_for

# Threshold for auto-attaching a new/reclustered cluster's centroid to an
# existing person's centroid, with NO further review — deliberately separate
# from clustering.DEFAULT_EPS (which governs which faces DBSCAN groups
# together in the first place). Raised from an earlier 0.6 to 0.92: the maintainer,
# after seeing 0.6 in practice, judged it unreliable ("many faces are almost
# similar but not the same") and asked that only near-certain matches ever
# happen silently — a wrong auto-match here silently hijacks a person's
# identity (finding F3). Anything below this but still plausible is offered
# as a review suggestion instead (see SUGGEST_MATCH_THRESHOLD, gate_face_match).
AUTO_MATCH_THRESHOLD = 0.92

# Below AUTO_MATCH_THRESHOLD but at least this similar, a candidate match is
# offered as a pending-review suggestion rather than either auto-attached or
# silently dropped — "keep them in the suggested tab" per the maintainer. Same floor
# `merge_suggestions` already uses for "these two persons look alike" — both
# are the same kind of judgment (close enough to ask about, not close enough
# to just do).
SUGGEST_MATCH_THRESHOLD = 0.5


@dataclass(frozen=True)
class PersonSummary:
    id: int
    auto_label: str
    name: str | None
    face_count: int
    media_count: int
    sample_face_ids: list[int]  # up to 4, largest-bbox-area first
    primary_folder_path: str | None = None


# Pairs of distinct persons whose centroids are at least this cosine-similar
# surface as "are these the same person?" suggestions. Deliberately below
# AUTO_MATCH_THRESHOLD: those are exactly the borderline pairs the
# clustering split-bias (clustering.DEFAULT_EPS) leaves as separate persons for
# the user to reconcile with one click, rather than risk a wrong auto-merge.
MERGE_SUGGESTION_MIN_SIM = 0.5
MAX_MERGE_SUGGESTIONS = 20


@dataclass(frozen=True)
class MergeSuggestion:
    person_a: int
    person_b: int
    similarity: float


@dataclass(frozen=True)
class FaceInfo:
    id: int
    file_id: int
    path: str   # relative to library root (posix)
    kind: str
    frame_no: int
    bbox: tuple[float, float, float, float]
    person_id: int | None
    confidence: float
    content_hash: str | None = None


@dataclass(frozen=True)
class FileFaces:
    """Input to persist_face_scan: one scanned file with its cached faces."""

    file_id: int         # files.id (already upserted)
    content_hash: str    # for logging/debugging
    decoded_ok: bool
    faces: list[CachedFace]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _normalized_mean(vectors: list[np.ndarray]) -> np.ndarray:
    if not vectors:
        return np.zeros(vectors[0].shape[0] if vectors else 1, dtype=np.float32)
    mean = np.mean(np.stack(vectors), axis=0).astype(np.float32)
    norm = float(np.linalg.norm(mean))
    return mean / norm if norm > 0 else mean


def next_auto_label(conn: sqlite3.Connection, provider_id: str) -> str:
    """Monotonically increasing Person_NNN label (safe after deletes)."""
    row = conn.execute(
        "SELECT auto_label FROM persons WHERE provider_id = ? ORDER BY id DESC LIMIT 1",
        (provider_id,),
    ).fetchone()
    if row is None:
        return "Person_001"
    label = row["auto_label"]
    try:
        n = int(label.split("_")[-1])
    except (ValueError, IndexError):
        n = 0
    return f"Person_{n + 1:03d}"


def upsert_file(
    conn: sqlite3.Connection,
    rel_path: str,
    kind: str,
    size: int,
    mtime: float,
    content_hash: str | None,
    decoded_ok: bool | None,
    phash: str | None = None,
    full_hash: str | None = None,
    width: int | None = None,
    height: int | None = None,
) -> int:
    """INSERT or UPDATE files row; returns stable files.id for the path.

    `phash` (schema v10, incremental near-dup cache) COALESCEs the same way
    decoded_ok does: a caller that isn't touching phash (e.g. a face scan
    updating decoded_ok only) passes None and the existing stored value
    survives, rather than being clobbered to NULL.
    """
    row = scoped.place(conn, rel_path) | {
        "kind": kind, "size": size, "mtime": mtime, "content_hash": content_hash,
        "decoded_ok": int(decoded_ok) if decoded_ok is not None else None, "phash": phash,
        "full_hash": full_hash, "width": width, "height": height}
    # A caller that does not know one of these passes None: the stored value stays, but only while
    # the file is unchanged.
    kept = ", ".join(
        f"{c}=CASE WHEN files.size=excluded.size AND files.mtime=excluded.mtime"
        f" THEN COALESCE(excluded.{c}, files.{c}) ELSE excluded.{c} END"
        for c in ("phash", "full_hash", "width", "height"))
    key = "volume_id, path_key" if scoped.folder_of(conn) else "path"
    conn.execute(
        f"""
        INSERT INTO main.files ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})
        ON CONFLICT({key}) DO UPDATE SET
            kind=excluded.kind, size=excluded.size, mtime=excluded.mtime,
            content_hash=excluded.content_hash,
            decoded_ok=COALESCE(excluded.decoded_ok, files.decoded_ok),
            {kept}
        """,
        tuple(row.values()),
    )
    return file_id_for(conn, rel_path)


def set_picture_size(conn: sqlite3.Connection, file_id: int, width: int, height: int) -> None:
    conn.execute("UPDATE main.files SET width = ?, height = ? WHERE id = ?", (width, height, file_id))


def load_person_centroids(conn: sqlite3.Connection, provider_id: str) -> dict[int, np.ndarray]:
    """person_id -> L2-normalized centroid, for every person with one."""
    rows = conn.execute(
        "SELECT id, centroid FROM persons WHERE provider_id = ? AND centroid IS NOT NULL",
        (provider_id,),
    ).fetchall()
    return {r["id"]: np.frombuffer(r["centroid"], dtype=np.float32).copy() for r in rows}


@dataclass(frozen=True)
class GateDecision:
    """What to do with a face that matched (or didn't match) a person."""

    person_id: int | None          # final person_id for the faces row (None if pending or unmatched)
    pending_person_id: int | None  # if set, stage a pending_matches row for this person
    record_assignment: bool        # whether to durably record face -> person_id (direct auto-attach only)


def gate_face_match(
    candidate_person_id: int | None,
    similarity: float,
    *,
    pending_enabled: bool,
    was_rejected: bool = False,
) -> GateDecision:
    """The one place that decides auto-attach vs. pending-review vs. no-match
    for a face's best-matching person candidate — used by both the full face
    scan (`persist_face_scan`, cluster-level match) and immediate per-file
    ingest (`core.ingest._match_faces_to_existing_persons`, single-face-level
    match) so there is one implementation of the safety gate, not a fork.

    Confidence-only gate — no named/unnamed distinction (the maintainer: a wrong
    silent attach is a wrong silent attach either way, named person or not).

    - No candidate at all, or a previously-rejected suggestion -> unmatched
      (person_id stays NULL).
    - similarity >= AUTO_MATCH_THRESHOLD -> auto-attach, no review.
    - `pending_enabled` and SUGGEST_MATCH_THRESHOLD <= similarity <
      AUTO_MATCH_THRESHOLD -> pending review (CLAUDE.md "review before
      commit") — the face's person_id is NOT set directly.
    - Otherwise (too weak a candidate, or pending disabled) -> unmatched.
    """
    if candidate_person_id is None or was_rejected:
        return GateDecision(person_id=None, pending_person_id=None, record_assignment=False)
    if similarity >= AUTO_MATCH_THRESHOLD:
        return GateDecision(person_id=candidate_person_id, pending_person_id=None, record_assignment=True)
    if pending_enabled and similarity >= SUGGEST_MATCH_THRESHOLD:
        return GateDecision(person_id=None, pending_person_id=candidate_person_id, record_assignment=False)
    return GateDecision(person_id=None, pending_person_id=None, record_assignment=False)


# ---------------------------------------------------------------------------
# Core persist
# ---------------------------------------------------------------------------

def persist_face_scan(
    conn: sqlite3.Connection,
    *,
    scan_id: str,
    provider_id: str,
    file_faces: list[FileFaces],
    labels: np.ndarray,        # one label per face across all FileFaces, in order
    owners: list[int],         # index into file_faces per label
    started_at: float,
    finished_at: float,
    params: dict,
    summary: dict,
    pending_for_named: bool = False,
    new_file_ids: set[int] | None = None,
) -> dict:
    """Persist a completed face-scan result in a single transaction.

    Steps:
    1. Delete all existing faces (and cascade pending_matches) for this provider.
    2. Look up any durable face_assignments for these faces (by content_hash +
       IOU bbox match) — a face that was previously confirmed (by clustering
       or by explicit user action) re-attaches directly to the same person,
       regardless of what DBSCAN clusters it with this time. This is what
       keeps identity stable across rescans (finding F3): re-clustering can
       still group these faces however it likes, but a pre-assigned face's
       own person_id is never decided by that cluster's aggregate match.
    3. Compute cluster centroids from current labels (over ALL faces,
       assigned or not — an anchor face already known to be person X pulls
       its cluster's match towards X, which is the desired behavior when a
       person's photos fragment into a second cluster on some scan).
    4. Match clusters to existing persons by cosine similarity — many-to-one
       (multiple clusters may each independently clear the bar for the same
       person; no first-come-first-served exclusion), centroid updated as a
       running mean weighted by prior durable assignment count, not
       overwritten wholesale.
    5. Insert/update person rows; never delete a person still referenced by
       a durable assignment, folder binding, or route choice, even if
       unnamed and unmatched this round.
    6. Insert faces rows: pre-assigned faces get their durable person_id
       directly (no pending review, they're already confirmed); otherwise
       fall back to cluster-based matching with pending_matches for named
       persons if requested. Any face that ends up with a concrete person_id
       from fresh cluster-matching gets that recorded as a new durable
       assignment for next time.
    7. Upsert the scans row (replace any prior faces scan).

    Returns summary dict augmented with people/faces/pending counts.
    """
    # --- 1. snapshot rejected pairs before deleting faces (cascade clears pending_matches) ---
    # We preserve rejections by re-suppressing pending_matches for the same
    # content_hash + frame_no + person_id after the rescan.
    rejected_pairs: set[tuple[str, int, int]] = set()
    for row in conn.execute(
        """
        SELECT fi.content_hash, f.frame_no, pm.person_id
        FROM pending_matches pm
        JOIN faces f ON f.id = pm.face_id
        JOIN files fi ON fi.id = f.file_id
        WHERE pm.decision = 'rejected' AND f.provider_id = ?
        """,
        (provider_id,),
    ):
        if row["content_hash"]:
            rejected_pairs.add((row["content_hash"], row["frame_no"], row["person_id"]))

    conn.execute("DELETE FROM main.faces WHERE provider_id = ? AND file_id IN (SELECT id FROM files)", (provider_id,))
    said_no = rejected_matches.load(conn, provider_id)

    # --- 2. durable re-attachment: find each face's prior assignment, if any ---
    assignments_by_hash: dict[str, list[face_assignments.Assignment]] = {}
    preassigned: dict[int, int] = {}  # flat_face_idx -> person_id

    flat_face_idx = 0
    for ff in file_faces:
        hash_assignments = assignments_by_hash.setdefault(
            ff.content_hash, face_assignments.assignments_for(conn, ff.content_hash, provider_id)
        )
        for cached_face in ff.faces:
            match = face_assignments.find_assignment(hash_assignments, cached_face.bbox, cached_face.frame_no)
            if match is not None:
                preassigned[flat_face_idx] = match.person_id
            flat_face_idx += 1

    # --- 3. cluster centroids ---
    # Group label → list of (file_faces idx, face idx within that file)
    cluster_embeddings: dict[int, list[np.ndarray]] = {}
    cluster_file_faces: dict[int, list[tuple[int, int]]] = {}  # label → [(ff_idx, face_idx)]

    flat_face_idx = 0
    for ff_idx, ff in enumerate(file_faces):
        for face_idx in range(len(ff.faces)):
            if flat_face_idx < len(labels):
                label = int(labels[flat_face_idx])
            else:
                label = -1
            if label != -1:  # noise
                cluster_embeddings.setdefault(label, []).append(ff.faces[face_idx].embedding)
                cluster_face_list = cluster_file_faces.setdefault(label, [])
                cluster_face_list.append((ff_idx, face_idx))
            flat_face_idx += 1

    cluster_centroids = {
        label: _normalized_mean(embs)
        for label, embs in cluster_embeddings.items()
    }
    cluster_sizes = {label: len(embs) for label, embs in cluster_embeddings.items()}

    # --- 4. load existing persons, many-to-one match (largest cluster first) ---
    existing_persons = conn.execute(
        "SELECT id, auto_label, name, centroid FROM persons WHERE provider_id = ?",
        (provider_id,),
    ).fetchall()

    # person_id → centroid ndarray
    person_centroids: dict[int, np.ndarray] = {}
    for p in existing_persons:
        if p["centroid"]:
            person_centroids[p["id"]] = np.frombuffer(p["centroid"], dtype=np.float32).copy()

    # prior durable assignment count per person — the "weight" behind its
    # current centroid, so a newly-matched cluster nudges it rather than
    # overwriting it outright.
    prior_weights: dict[int, int] = {
        r["person_id"]: r["n"]
        for r in conn.execute(
            "SELECT person_id, COUNT(*) AS n FROM face_assignments WHERE provider_id = ? GROUP BY person_id",
            (provider_id,),
        )
    }

    # many-to-one match: every cluster picks its best person independently —
    # no first-come-first-served exclusion, so a person's photos that split
    # into a second cluster this scan can still both find their way home.
    sorted_labels = sorted(cluster_sizes.keys(), key=lambda l: cluster_sizes[l], reverse=True)
    cluster_to_person: dict[int, int] = {}  # cluster label → person id (cleared AUTO_MATCH_THRESHOLD, auto-attach)

    # Every candidate worth reporting at all (>= SUGGEST_MATCH_THRESHOLD),
    # kept separately from `cluster_to_person` so the per-face loop (step 6)
    # can offer a pending suggestion for a candidate that didn't clear the
    # auto-attach bar, without that candidate ever influencing this person's
    # centroid (only `cluster_to_person` entries do, below).
    cluster_best_match: dict[int, tuple[int, float]] = {}

    for label in sorted_labels:
        centroid = cluster_centroids[label]
        best_sim = 0.0
        best_pid = None
        for pid, pcent in person_centroids.items():
            sim = float(np.dot(centroid, pcent))
            if sim > best_sim:
                best_sim = sim
                best_pid = pid
        if best_pid is None:
            continue
        if best_sim >= SUGGEST_MATCH_THRESHOLD:
            cluster_best_match[label] = (best_pid, best_sim)
        if best_sim >= AUTO_MATCH_THRESHOLD:
            cluster_to_person[label] = best_pid

    # --- 5. upsert persons ---
    # matched persons' centroids move as a running mean, weighted by how many
    # faces were already durably assigned to them, so one large new cluster
    # can't redefine a person's identity outright.
    clusters_by_person: dict[int, list[int]] = {}
    for label, pid in cluster_to_person.items():
        clusters_by_person.setdefault(pid, []).append(label)

    for pid, labels_for_person in clusters_by_person.items():
        new_size = sum(cluster_sizes[label] for label in labels_for_person)
        new_centroid = _normalized_mean([cluster_centroids[label] for label in labels_for_person])
        prior_weight = prior_weights.get(pid, 0)
        if prior_weight > 0 and pid in person_centroids:
            blended = (prior_weight * person_centroids[pid] + new_size * new_centroid) / (prior_weight + new_size)
            norm = float(np.linalg.norm(blended))
            final_centroid = (blended / norm if norm > 0 else blended).astype(np.float32)
        else:
            final_centroid = new_centroid
        conn.execute(
            "UPDATE main.persons SET centroid = ? WHERE id = ?",
            (final_centroid.tobytes(), pid),
        )

    # new persons for unmatched clusters
    for label in sorted_labels:
        if label not in cluster_to_person:
            auto_label = next_auto_label(conn, provider_id)
            centroid_blob = cluster_centroids[label].tobytes()
            person_id = add_person(conn, auto_label, None, provider_id)
            set_person_centroid(conn, person_id, centroid_blob)
            cluster_to_person[label] = person_id

    # remove persons with no matching cluster this round — but never one a
    # durable assignment, folder binding, or route choice still points to
    # (finding F3 scenario 3: an unnamed binding member missing one scan's
    # match used to vanish and cascade out of the binding silently).
    # A person a face is re-attached to (step 2) gets faces this round too, whatever the
    # clustering did: deleting them here broke step 6's insert (a scan's final save after its
    # quick-pass save, whose cluster bookkeeping is all that references the person).
    matched_person_ids = set(cluster_to_person.values()) | set(preassigned.values())
    dropped_person_ids: set[int] = set()
    for p in existing_persons:
        if p["id"] not in matched_person_ids:
            if p["name"] is None and not face_assignments.person_is_referenced(conn, p["id"]):
                delete_person(conn, p["id"])
                dropped_person_ids.add(p["id"])
            # named or still-referenced persons kept with 0 faces this round

    # --- 6. insert faces ---
    new_file_ids = new_file_ids or set()
    pending_count = 0

    flat_face_idx = 0
    for ff in file_faces:
        for face_idx, cached_face in enumerate(ff.faces):
            if flat_face_idx < len(labels):
                label = int(labels[flat_face_idx])
            else:
                label = -1

            prior_pid = preassigned.get(flat_face_idx)
            # A durably re-attached face is already confirmed — skip cluster
            # matching and pending review entirely for it, whatever DBSCAN
            # clustered it with this time.
            assigned_pid = prior_pid if prior_pid is not None else cluster_to_person.get(label)
            if prior_pid is None and assigned_pid is not None and rejected_matches.is_rejected(
                    said_no, ff.content_hash, cached_face.bbox, assigned_pid, cached_face.frame_no):
                assigned_pid = None

            embedding_blob = np.asarray(cached_face.embedding, dtype=np.float32).tobytes()
            face_db_id = add_face(
                conn, ff.file_id, provider_id, cached_face.frame_no, cached_face.bbox, embedding_blob,
                assigned_pid,   # patched below if a rejected auto-attach
                1.0 if assigned_pid is not None else 0.0)
            final_pid = assigned_pid
            has_pending = False

            # M6 pending logic, confidence-gated (see gate_face_match): a new
            # file's face whose best candidate cleared SUGGEST_MATCH_THRESHOLD
            # but not AUTO_MATCH_THRESHOLD gets a pending suggestion IN
            # ADDITION to its own (possibly brand-new) `assigned_pid` — unlike
            # the old named-person gate, this never blanks the face's own
            # person_id; the suggestion is an offer to reassign, not a hold.
            # Only for a *freshly* cluster-matched face — a durably
            # re-attached face was already confirmed in an earlier session
            # (prior_pid is not None bypasses this whole block).
            if prior_pid is None and ff.file_id in new_file_ids:
                best = cluster_best_match.get(label)
                # Not a question about someone this save just dropped (no faces left to show).
                if best is not None and best[0] not in dropped_person_ids:
                    best_pid, best_sim = best
                    was_rejected = (ff.content_hash, cached_face.frame_no, best_pid) in rejected_pairs or (
                        rejected_matches.is_rejected(said_no, ff.content_hash, cached_face.bbox, best_pid,
                                                     cached_face.frame_no))
                    decision = gate_face_match(
                        best_pid, best_sim,
                        pending_enabled=pending_for_named, was_rejected=was_rejected,
                    )
                    if decision.pending_person_id is not None:
                        add_pending_match(conn, face_db_id, decision.pending_person_id, best_sim)
                        pending_count += 1
                        has_pending = True
                        # assigned_pid (its own cluster's identity) stands — this is an
                        # offer to reassign, not a hold, unlike the old named-person gate.
                    elif decision.person_id is None and assigned_pid is not None:
                        # was_rejected on what would otherwise have auto-attached.
                        set_face_person(conn, face_db_id, None)
                        final_pid = None
                    # else: decision.person_id == assigned_pid — already
                    # inserted as-is (auto-attach), nothing further to do.

            # Record a durable assignment for any face that lands on a
            # concrete person_id via *this* scan's clustering (not a pending
            # match awaiting review, not a rejection) — that's what makes it
            # sticky for every future rescan. Already-durable re-attachments
            # (prior_pid is not None) are left untouched, not re-recorded.
            # A face with an unresolved pending suggestion is deliberately
            # left un-recorded too — durably pinning its own (possibly
            # brand-new) cluster identity here would make the next rescan's
            # `preassigned` short-circuit skip regenerating the suggestion
            # entirely, silently dropping it before the user ever sees it.
            # ponytail: a repeated full rescan while the same suggestion sits
            # undecided churns a fresh Person_NNN id for that cluster each
            # time (the old one gets pruned as unreferenced) — cosmetic id
            # churn, not data loss; revisit only if that number visibly jumps
            # around in the UI often enough to bother users.
            if prior_pid is None and final_pid is not None and not has_pending:
                face_assignments.record_assignment(
                    conn,
                    ff.content_hash,
                    provider_id,
                    cached_face.bbox,
                    final_pid,
                    source="cluster",
                    frame_no=cached_face.frame_no,
                    existing=assignments_by_hash.get(ff.content_hash),
                )

            flat_face_idx += 1

    # --- 6. upsert scan row (replace any prior faces scan) ---
    conn.execute("DELETE FROM main.scans WHERE id IN (SELECT id FROM scans WHERE type = 'faces')")
    final_summary = {**summary, "pending": pending_count}
    scoped.insert(conn, "scans", {
        "id": scan_id, "type": "faces", "state": "succeeded", "params": json.dumps(params),
        "started_at": started_at, "finished_at": finished_at, "summary": json.dumps(final_summary)})
    conn.commit()
    return final_summary


# ---------------------------------------------------------------------------
# Read helpers
# ---------------------------------------------------------------------------

def latest_faces_scan(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM scans WHERE type = 'faces' ORDER BY finished_at DESC LIMIT 1"
    ).fetchone()


def list_person_summaries(conn: sqlite3.Connection, provider_id: str) -> list[PersonSummary]:
    persons = conn.execute(
        "SELECT id, auto_label, name, primary_folder_path FROM persons WHERE provider_id = ?",
        (provider_id,),
    ).fetchall()

    # Grouped, never a query per person: the app asks for this on every sidebar refresh.
    counts = {r["person_id"]: (r["faces"], r["media"]) for r in conn.execute(
        "SELECT person_id, COUNT(*) AS faces, COUNT(DISTINCT file_id) AS media FROM faces"
        " WHERE provider_id = ? AND person_id IS NOT NULL GROUP BY person_id", (provider_id,))}
    # Sample faces: up to 4, largest bbox area first
    samples: dict[int, list[int]] = {}
    for r in conn.execute(
        """SELECT person_id, id FROM (
               SELECT person_id, id, ROW_NUMBER() OVER (
                   PARTITION BY person_id ORDER BY (bbox_x2 - bbox_x1) * (bbox_y2 - bbox_y1) DESC, id) AS n
               FROM faces WHERE provider_id = ? AND person_id IS NOT NULL)
           WHERE n <= 4 ORDER BY person_id, n""", (provider_id,)):
        samples.setdefault(r["person_id"], []).append(r["id"])
    return [
        PersonSummary(
            id=p["id"], auto_label=p["auto_label"], name=p["name"],
            face_count=counts.get(p["id"], (0, 0))[0], media_count=counts.get(p["id"], (0, 0))[1],
            sample_face_ids=samples.get(p["id"], []), primary_folder_path=p["primary_folder_path"],
        )
        for p in persons
    ]


# ADR-0001 §Q13 recurrence floor. An unnamed cluster earns a spot on the
# browsable "recurring unnamed faces" surface once it appears in at least this
# many distinct media files; one-off background faces stay hidden behind a
# "show all" hatch (min_appearances=1) so strangers never bloat the list. A
# calibration knob, not a law — raise it if the surface still feels noisy.
RECURRENCE_FLOOR = 2


def list_recurring_unnamed(
    conn: sqlite3.Connection, provider_id: str, min_appearances: int = RECURRENCE_FLOOR
) -> tuple[list[PersonSummary], int]:
    """Unnamed clusters (name IS NULL) ranked by media appearance count desc,
    filtered to those appearing in >= min_appearances distinct media. Returns
    (filtered summaries, total unnamed count); the total lets the UI report how
    many clusters sit below the floor for the "show all" escape hatch."""
    unnamed = [s for s in list_person_summaries(conn, provider_id) if s.name is None]
    shown = sorted(
        (s for s in unnamed if s.media_count >= min_appearances),
        key=lambda s: s.media_count,
        reverse=True,
    )
    return shown, len(unnamed)


def rename_person(conn: sqlite3.Connection, person_id: int, name: str | None) -> bool:
    """On the app-wide index one name is one person: anyone else with that name joins this one,
    who keeps their number (the screen that renamed them still holds it)."""
    named = name if name and name.strip() else None
    cur = conn.execute("UPDATE main.persons SET name = ? WHERE id = ?", (named, person_id))
    conn.commit()
    row = conn.execute("SELECT provider_id FROM persons WHERE id = ?", (person_id,)).fetchone()
    if named and row is not None and scoped.folder_of(conn):
        from mediamind.core.faces.teach import name_key
        from mediamind.store.face_writes import person_named

        while (other := person_named(conn, row["provider_id"], name_key(named), but=person_id)) is not None:
            if not merge_persons(conn, other, person_id):
                break
    return cur.rowcount > 0


def set_primary_folder(conn: sqlite3.Connection, person_id: int, path: str | None) -> bool:
    """Set (or clear, with path=None) a person's primary folder — the
    library-relative destination `organize_plan.build_organize_plan_with_stats`
    routes their matched files into directly when scoped to this person
    (`target_override`), bypassing the default People/<name> convention.
    Path validation (`safe_dest_folder_rel`) happens in the API route, not
    here, matching how other routes already validate before calling the
    store."""
    changed = set_person_fact(conn, person_id, "primary_folder_path", path)
    conn.commit()
    return changed > 0


def merge_persons(conn: sqlite3.Connection, source_id: int, target_id: int) -> bool:
    """Move all faces from source to target, recompute centroid, delete source."""
    if source_id == target_id:
        return False
    source = conn.execute("SELECT provider_id FROM persons WHERE id = ?", (source_id,)).fetchone()
    target = conn.execute("SELECT provider_id FROM persons WHERE id = ?", (target_id,)).fetchone()
    if source is None or target is None:
        return False
    if source["provider_id"] != target["provider_id"]:
        return False

    conn.execute(
        "UPDATE main.faces SET person_id = ? WHERE person_id = ?",
        (target_id, source_id),
    )
    face_assignments.repoint_person(conn, source_id, target_id)
    merge_person_folders(conn, source_id, target_id)
    repoint_person_records(conn, source_id, target_id)
    conn.execute("DELETE FROM main.persons WHERE id = ?", (source_id,))

    # Recompute centroid for target from its faces' embeddings
    rows = conn.execute(
        "SELECT embedding FROM main.faces WHERE person_id = ?", (target_id,)
    ).fetchall()
    if rows:
        vectors = [np.frombuffer(r["embedding"], dtype=np.float32).copy() for r in rows]
        new_centroid = _normalized_mean(vectors)
        conn.execute(
            "UPDATE main.persons SET centroid = ? WHERE id = ?",
            (new_centroid.tobytes(), target_id),
        )

    conn.commit()
    return True


def merge_suggestions(
    conn: sqlite3.Connection, provider_id: str, min_sim: float = MERGE_SUGGESTION_MIN_SIM
) -> list[MergeSuggestion]:
    """Person pairs likely to be the same person, most-similar first.

    Centroids are stored normalized, so the dot product is cosine similarity.
    O(n²) over persons is fine — a library has dozens of persons, not millions;
    the result is capped so an over-split library can't flood the UI. Pairs the
    user has dismissed as "not the same" (see dismiss_merge_suggestion) are
    excluded.
    """
    rows = conn.execute(
        "SELECT id, centroid FROM persons WHERE provider_id = ? AND centroid IS NOT NULL",
        (provider_id,),
    ).fetchall()
    dismissed = {
        (r["person_a_id"], r["person_b_id"])
        for r in conn.execute("SELECT person_a_id, person_b_id FROM dismissed_merge_suggestions")
    }
    persons = [(r["id"], np.frombuffer(r["centroid"], dtype=np.float32)) for r in rows]
    out: list[MergeSuggestion] = []
    for i in range(len(persons)):
        for j in range(i + 1, len(persons)):
            pid_a, pid_b = persons[i][0], persons[j][0]
            if (min(pid_a, pid_b), max(pid_a, pid_b)) in dismissed:
                continue
            sim = float(np.dot(persons[i][1], persons[j][1]))
            if sim >= min_sim:
                out.append(MergeSuggestion(pid_a, pid_b, sim))
    out.sort(key=lambda s: s.similarity, reverse=True)
    return out[:MAX_MERGE_SUGGESTIONS]


def dismiss_merge_suggestion(conn: sqlite3.Connection, person_a_id: int, person_b_id: int) -> None:
    """Record "not the same person" for this pair so merge_suggestions stops
    offering it. Normalized to (min, max) id order so lookup doesn't care
    which side of the pair the caller passes first."""
    lo, hi = min(person_a_id, person_b_id), max(person_a_id, person_b_id)
    conn.execute(
        "INSERT OR IGNORE INTO main.dismissed_merge_suggestions (person_a_id, person_b_id, created_at) "
        "VALUES (?, ?, ?)",
        (lo, hi, time.time()),
    )
    conn.commit()


def get_face(conn: sqlite3.Connection, face_id: int) -> FaceInfo | None:
    # main.faces by its key, then this folder's view of files: the view of faces lists the
    # folder's files again on every read (10 ms a face at 20,000 files; docs/WHOS_WHO_SPEED.md).
    row = conn.execute(
        """
        SELECT f.id, f.file_id, fi.path, fi.kind,
               f.frame_no, f.bbox_x1, f.bbox_y1, f.bbox_x2, f.bbox_y2,
               f.person_id, f.confidence, fi.content_hash
        FROM main.faces f JOIN files fi ON fi.id = f.file_id
        WHERE f.id = ?
        """,
        (face_id,),
    ).fetchone()
    if row is None:
        return None
    return FaceInfo(
        content_hash=row["content_hash"],
        id=row["id"],
        file_id=row["file_id"],
        path=row["path"],
        kind=row["kind"],
        frame_no=row["frame_no"],
        bbox=(row["bbox_x1"], row["bbox_y1"], row["bbox_x2"], row["bbox_y2"]),
        person_id=row["person_id"],
        confidence=row["confidence"],
    )


@dataclass(frozen=True)
class PersonFile:
    file_id: int
    path: str            # relative to library root (posix)
    content_hash: str | None


def files_for_person(conn: sqlite3.Connection, person_id: int) -> list[PersonFile]:
    """Every distinct file this person is tagged in — lean shape (no face
    crop/bbox fields) for callers that need identity (content_hash) rather
    than a display tile, e.g. cross-library move-suggestion generation
    (`core/global_people.py`)."""
    rows = conn.execute(
        """
        SELECT DISTINCT fi.id AS file_id, fi.path, fi.content_hash
        FROM main.faces f JOIN files fi ON fi.id = f.file_id
        WHERE f.person_id = ?
        """,
        (person_id,),
    ).fetchall()
    return [PersonFile(file_id=r["file_id"], path=r["path"], content_hash=r["content_hash"]) for r in rows]


def files_per_person(conn: sqlite3.Connection, person_ids: list[int]) -> dict[int, int]:
    """How many of this folder's files each of these people is in, in one read. The file list is
    the folder's (a view in the one-index layout), the faces are read by key: joining the folder's
    view of the faces to its people took over 50 ms for each person."""
    return dict(conn.execute(
        "SELECT f.person_id, COUNT(DISTINCT f.file_id) FROM files fi JOIN main.faces f ON f.file_id = fi.id"
        " WHERE f.person_id IN (SELECT value FROM json_each(?)) GROUP BY f.person_id",
        (json.dumps(sorted(set(person_ids))),)).fetchall())


def person_media(conn: sqlite3.Connection, person_id: int) -> list[FaceInfo]:
    """One FaceInfo per distinct file for this person (the face with largest bbox).

    Byte-identical copies at different paths (same files.content_hash) collapse
    to a single tile, keyed on the lexicographically-first path so the pick is
    deterministic. Files with no hash (never dedupe-scanned) never collapse
    with anything, including each other.
    """
    # The person's faces by key (idx_faces_person), then the choosing here: choosing in SQL asked the
    # folder's views twice more for every face, over 8 s for a person of a 20,000-file folder.
    of_file: dict[int, sqlite3.Row] = {}
    for r in conn.execute(
        """
        SELECT f.id, f.file_id, fi.path, fi.kind,
               f.frame_no, f.bbox_x1, f.bbox_y1, f.bbox_x2, f.bbox_y2,
               f.person_id, f.confidence, fi.content_hash
        FROM main.faces f JOIN files fi ON fi.id = f.file_id
        WHERE f.person_id = ?
        ORDER BY (f.bbox_x2 - f.bbox_x1) * (f.bbox_y2 - f.bbox_y1) DESC, f.id
        """,
        (person_id,),
    ):
        of_file.setdefault(r["file_id"], r)
    rows = []
    shown: set[str] = set()
    for r in sorted(of_file.values(), key=lambda r: r["path"]):
        if r["content_hash"] is not None:
            if r["content_hash"] in shown:
                continue
            shown.add(r["content_hash"])
        rows.append(r)
    return [
        FaceInfo(
            id=r["id"],
            file_id=r["file_id"],
            path=r["path"],
            kind=r["kind"],
            frame_no=r["frame_no"],
            bbox=(r["bbox_x1"], r["bbox_y1"], r["bbox_x2"], r["bbox_y2"]),
            person_id=r["person_id"],
            confidence=r["confidence"],
            content_hash=r["content_hash"],
        )
        for r in rows
    ]


@dataclass(frozen=True)
class PlacementFile:
    """A file attributed to a person purely by folder placement (ADR-0010):
    it sits directly inside one of the person's bound folders but the face
    model never matched them in it (no face, or a different person's face).
    It carries no `faces` row for this person, so `person_media` misses it —
    yet on organize it stays put as theirs, so their view should show it."""

    file_id: int
    path: str
    kind: str


def person_placement_media(conn: sqlite3.Connection, person_id: int) -> list[PlacementFile]:
    """Files directly inside this person's bound folder(s) that `person_media`
    doesn't already return (no matching face for this person). ADR-0010:
    placement is a confirmed human label the model can't override, so these
    belong in the person's view alongside the face-matched ones."""
    from pathlib import PurePosixPath

    folders = [
        r["folder_rel"]
        for r in conn.execute(
            "SELECT b.folder_rel FROM folder_bindings b "
            "JOIN folder_binding_members m ON m.binding_id = b.id "
            "WHERE m.person_id = ?",
            (person_id,),
        ).fetchall()
    ]
    if not folders:
        return []

    theirs = {r[0] for r in conn.execute("SELECT DISTINCT file_id FROM main.faces WHERE person_id = ?", (person_id,))}
    seen: set[int] = set()
    out: list[PlacementFile] = []
    for folder_rel in folders:
        # LIKE narrows to the subtree; the parent check keeps only files sitting
        # *directly* inside the folder (a nested subfolder may be someone else's
        # bound folder) — same idiom as duplicate_move_file_ids.
        rows = conn.execute(
            "SELECT id, path, kind FROM files WHERE path LIKE ? ORDER BY path",
            (folder_rel + "/%",),
        ).fetchall()
        for r in rows:
            if r["id"] in seen:
                continue
            if PurePosixPath(r["path"]).parent.as_posix() != folder_rel:
                continue
            if r["id"] in theirs:
                continue
            seen.add(r["id"])
            out.append(PlacementFile(file_id=r["id"], path=r["path"], kind=r["kind"]))
    return out


def file_ids_with_faces(conn: sqlite3.Connection, provider_id: str) -> set[int]:
    """Return file_ids that already have faces rows for this provider."""
    rows = conn.execute(
        "SELECT DISTINCT file_id FROM faces WHERE provider_id = ?", (provider_id,)
    ).fetchall()
    return {r["file_id"] for r in rows}
