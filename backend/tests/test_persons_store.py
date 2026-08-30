"""Unit tests for store/persons.py — model-free, in-memory DB."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from mediamind.store.db import open_db
from mediamind.store.embeddings import CachedFace
from mediamind.store.persons import (
    RECURRENCE_FLOOR,
    FileFaces,
    dismiss_merge_suggestion,
    list_person_summaries,
    list_recurring_unnamed,
    merge_persons,
    merge_suggestions,
    next_auto_label,
    person_media,
    person_placement_media,
    persist_face_scan,
    rename_person,
    set_primary_folder,
    upsert_file,
)

PROVIDER = "fake-color"


@pytest.fixture
def conn(tmp_path: Path):
    db = open_db(tmp_path / ".mediamind" / "index.db")
    yield db
    db.close()


def _embedding(r: float, g: float, b: float) -> np.ndarray:
    v = np.array([r, g, b], dtype=np.float32)
    return v / np.linalg.norm(v)


def _fake_face(r: float, g: float, b: float) -> CachedFace:
    return CachedFace(frame_no=0, bbox=(0.0, 0.0, 64.0, 64.0), embedding=_embedding(r, g, b))


def _do_scan(conn, file_faces: list[FileFaces], labels: list[int]) -> dict:
    import time
    return persist_face_scan(
        conn,
        scan_id="test-scan",
        provider_id=PROVIDER,
        file_faces=file_faces,
        labels=np.array(labels, dtype=int),
        owners=[i for i, ff in enumerate(file_faces) for _ in ff.faces],
        started_at=time.time() - 1,
        finished_at=time.time(),
        params={"provider_id": PROVIDER},
        summary={"files": len(file_faces), "faces": sum(len(ff.faces) for ff in file_faces), "people": len(set(l for l in labels if l != -1))},
    )


# ---------------------------------------------------------------------------
# next_auto_label
# ---------------------------------------------------------------------------

def test_auto_label_starts_at_001(conn):
    assert next_auto_label(conn, PROVIDER) == "Person_001"


def test_auto_label_increments(conn):
    fid = upsert_file(conn, "a.jpg", "photo", 1000, 0.0, "hash_a", True)
    conn.execute(
        "INSERT INTO persons (auto_label, name, provider_id) VALUES (?, NULL, ?)",
        ("Person_003", PROVIDER),
    )
    conn.commit()
    assert next_auto_label(conn, PROVIDER) == "Person_004"


# ---------------------------------------------------------------------------
# persist_face_scan — basic reconciliation
# ---------------------------------------------------------------------------

def test_scan_creates_two_persons(conn):
    fid_red = upsert_file(conn, "red.jpg", "photo", 100, 0.0, "hash_r", True)
    fid_blue = upsert_file(conn, "blue.jpg", "photo", 100, 0.0, "hash_b", True)
    conn.commit()

    file_faces = [
        FileFaces(file_id=fid_red, content_hash="hash_r", decoded_ok=True, faces=[_fake_face(1, 0, 0)]),
        FileFaces(file_id=fid_blue, content_hash="hash_b", decoded_ok=True, faces=[_fake_face(0, 0, 1)]),
    ]
    _do_scan(conn, file_faces, labels=[0, 1])

    summaries = list_person_summaries(conn, PROVIDER)
    assert len(summaries) == 2
    assert all(s.face_count == 1 for s in summaries)


def _build_unnamed_clusters(conn) -> None:
    """Three unnamed clusters: red in 3 media, green in 2, blue in 1 (two
    faces in a single file). All start unnamed."""
    faces = []
    labels = []
    plan = [
        ("r1.jpg", [(1, 0, 0)]), ("r2.jpg", [(1, 0, 0)]), ("r3.jpg", [(1, 0, 0)]),
        ("g1.jpg", [(0, 1, 0)]), ("g2.jpg", [(0, 1, 0)]),
        ("b1.jpg", [(0, 0, 1), (0, 0, 1)]),
    ]
    label_of = {0: 0, 1: 0, 2: 0, 3: 1, 4: 1, 5: 2}  # by file index
    for i, (name, cols) in enumerate(plan):
        fid = upsert_file(conn, name, "photo", 100, 0.0, f"h_{name}", True)
        faces.append(FileFaces(file_id=fid, content_hash=f"h_{name}", decoded_ok=True,
                               faces=[_fake_face(*c) for c in cols]))
        labels += [label_of[i]] * len(cols)
    conn.commit()
    _do_scan(conn, faces, labels=labels)


def test_recurring_unnamed_floor_ranks_and_filters(conn):
    _build_unnamed_clusters(conn)
    shown, total = list_recurring_unnamed(conn, PROVIDER)  # default floor = 2
    assert total == 3
    assert [s.media_count for s in shown] == [3, 2]  # blue (1 medium) below floor
    assert RECURRENCE_FLOOR == 2


def test_recurring_unnamed_show_all(conn):
    _build_unnamed_clusters(conn)
    shown, total = list_recurring_unnamed(conn, PROVIDER, min_appearances=1)
    assert total == 3
    assert [s.media_count for s in shown] == [3, 2, 1]  # ranked desc, none hidden


def test_recurring_unnamed_excludes_named(conn):
    _build_unnamed_clusters(conn)
    top = list_recurring_unnamed(conn, PROVIDER, min_appearances=1)[0][0]
    rename_person(conn, top.id, "Alice")
    shown, total = list_recurring_unnamed(conn, PROVIDER, min_appearances=1)
    assert total == 2  # named person no longer counts as unnamed
    assert all(s.id != top.id for s in shown)


def test_noise_faces_not_assigned(conn):
    fid = upsert_file(conn, "noise.jpg", "photo", 100, 0.0, "hash_n", True)
    conn.commit()
    file_faces = [
        FileFaces(file_id=fid, content_hash="hash_n", decoded_ok=True, faces=[_fake_face(0.5, 0.5, 0.5)]),
    ]
    _do_scan(conn, file_faces, labels=[-1])  # noise

    unassigned = conn.execute("SELECT COUNT(*) FROM faces WHERE person_id IS NULL").fetchone()[0]
    assert unassigned == 1
    persons = conn.execute("SELECT * FROM persons WHERE provider_id = ?", (PROVIDER,)).fetchall()
    assert len(persons) == 0


def test_rescan_preserves_named_person(conn):
    fid = upsert_file(conn, "red.jpg", "photo", 100, 0.0, "hash_r", True)
    conn.commit()
    file_faces = [FileFaces(file_id=fid, content_hash="hash_r", decoded_ok=True, faces=[_fake_face(1, 0, 0)])]
    _do_scan(conn, file_faces, labels=[0])

    # Name the person
    pid = conn.execute("SELECT id FROM persons WHERE provider_id = ?", (PROVIDER,)).fetchone()["id"]
    rename_person(conn, pid, "Alice")

    # Re-scan (same embedding → same cluster → same person)
    conn.execute("DELETE FROM scans")
    conn.commit()
    _do_scan(conn, file_faces, labels=[0])

    persons = list_person_summaries(conn, PROVIDER)
    assert any(p.name == "Alice" for p in persons)


def test_unnamed_person_removed_when_unmatched(conn):
    fid = upsert_file(conn, "red.jpg", "photo", 100, 0.0, "hash_r", True)
    fid2 = upsert_file(conn, "blue.jpg", "photo", 100, 0.0, "hash_b", True)
    conn.commit()
    file_faces = [
        FileFaces(file_id=fid, content_hash="hash_r", decoded_ok=True, faces=[_fake_face(1, 0, 0)]),
    ]
    _do_scan(conn, file_faces, labels=[0])
    assert len(list_person_summaries(conn, PROVIDER)) == 1

    # Re-scan with only blue — the red person (unnamed) should be removed
    conn.execute("DELETE FROM scans")
    conn.commit()
    file_faces2 = [
        FileFaces(file_id=fid2, content_hash="hash_b", decoded_ok=True, faces=[_fake_face(0, 0, 1)]),
    ]
    _do_scan(conn, file_faces2, labels=[0])
    persons = list_person_summaries(conn, PROVIDER)
    assert len(persons) == 1  # only blue person


# ---------------------------------------------------------------------------
# rename_person / merge_persons
# ---------------------------------------------------------------------------

def test_rename_person(conn):
    fid = upsert_file(conn, "r.jpg", "photo", 100, 0.0, "h_r", True)
    conn.commit()
    file_faces = [FileFaces(file_id=fid, content_hash="h_r", decoded_ok=True, faces=[_fake_face(1, 0, 0)])]
    _do_scan(conn, file_faces, labels=[0])

    pid = conn.execute("SELECT id FROM persons WHERE provider_id = ?", (PROVIDER,)).fetchone()["id"]
    ok = rename_person(conn, pid, "Bob")
    assert ok is True
    row = conn.execute("SELECT name FROM persons WHERE id = ?", (pid,)).fetchone()
    assert row["name"] == "Bob"


def test_rename_person_clears_with_none(conn):
    fid = upsert_file(conn, "r.jpg", "photo", 100, 0.0, "h_r", True)
    conn.commit()
    file_faces = [FileFaces(file_id=fid, content_hash="h_r", decoded_ok=True, faces=[_fake_face(1, 0, 0)])]
    _do_scan(conn, file_faces, labels=[0])

    pid = conn.execute("SELECT id FROM persons WHERE provider_id = ?", (PROVIDER,)).fetchone()["id"]
    rename_person(conn, pid, "Temp")
    rename_person(conn, pid, None)
    row = conn.execute("SELECT name FROM persons WHERE id = ?", (pid,)).fetchone()
    assert row["name"] is None


def test_merge_persons_moves_faces(conn):
    fid1 = upsert_file(conn, "r.jpg", "photo", 100, 0.0, "h_r", True)
    fid2 = upsert_file(conn, "b.jpg", "photo", 100, 0.0, "h_b", True)
    conn.commit()
    file_faces = [
        FileFaces(file_id=fid1, content_hash="h_r", decoded_ok=True, faces=[_fake_face(1, 0, 0)]),
        FileFaces(file_id=fid2, content_hash="h_b", decoded_ok=True, faces=[_fake_face(0.9, 0.1, 0)]),
    ]
    _do_scan(conn, file_faces, labels=[0, 1])

    ids = [row["id"] for row in conn.execute("SELECT id FROM persons WHERE provider_id = ? ORDER BY id", (PROVIDER,)).fetchall()]
    assert len(ids) == 2

    ok = merge_persons(conn, ids[0], ids[1])
    assert ok is True

    remaining = conn.execute("SELECT * FROM persons WHERE provider_id = ?", (PROVIDER,)).fetchall()
    assert len(remaining) == 1
    assert remaining[0]["id"] == ids[1]

    face_count = conn.execute("SELECT COUNT(*) FROM faces WHERE person_id = ?", (ids[1],)).fetchone()[0]
    assert face_count == 2


def test_merge_same_person_returns_false(conn):
    fid = upsert_file(conn, "r.jpg", "photo", 100, 0.0, "h", True)
    conn.commit()
    file_faces = [FileFaces(file_id=fid, content_hash="h", decoded_ok=True, faces=[_fake_face(1, 0, 0)])]
    _do_scan(conn, file_faces, labels=[0])

    pid = conn.execute("SELECT id FROM persons WHERE provider_id = ?", (PROVIDER,)).fetchone()["id"]
    assert merge_persons(conn, pid, pid) is False


# ---------------------------------------------------------------------------
# pending_for_named (confidence-gated: SUGGEST_MATCH_THRESHOLD..AUTO_MATCH_THRESHOLD
# offers a pending suggestion regardless of named/unnamed; >= AUTO_MATCH_THRESHOLD
# auto-attaches even to a named person, per the maintainer's revised decision)
# ---------------------------------------------------------------------------

def test_pending_match_created_for_named_person(conn):
    fid = upsert_file(conn, "r.jpg", "photo", 100, 0.0, "h_r", True)
    conn.commit()
    file_faces = [FileFaces(file_id=fid, content_hash="h_r", decoded_ok=True, faces=[_fake_face(1, 0, 0)])]
    _do_scan(conn, file_faces, labels=[0])

    # Name the person
    pid = conn.execute("SELECT id FROM persons WHERE provider_id = ?", (PROVIDER,)).fetchone()["id"]
    rename_person(conn, pid, "Carol")

    # New file, own cluster, moderately similar to Carol (~0.71 — well below
    # AUTO_MATCH_THRESHOLD but above SUGGEST_MATCH_THRESHOLD) → pending, not
    # auto-attached and not silently dropped.
    fid2 = upsert_file(conn, "r2.jpg", "photo", 100, 0.0, "h_r2", True)
    conn.execute("DELETE FROM scans")
    conn.commit()

    import time
    file_faces2 = [
        FileFaces(file_id=fid, content_hash="h_r", decoded_ok=True, faces=[_fake_face(1, 0, 0)]),
        FileFaces(file_id=fid2, content_hash="h_r2", decoded_ok=True, faces=[_fake_face(0.7, 0.7, 0)]),
    ]
    persist_face_scan(
        conn,
        scan_id="test-scan-2",
        provider_id=PROVIDER,
        file_faces=file_faces2,
        labels=np.array([0, 1]),
        owners=[0, 1],
        started_at=time.time() - 1,
        finished_at=time.time(),
        params={"provider_id": PROVIDER},
        summary={"files": 2, "faces": 2, "people": 1},
        pending_for_named=True,
        new_file_ids={fid2},
    )

    pending = conn.execute("SELECT * FROM pending_matches WHERE decision IS NULL").fetchall()
    assert len(pending) == 1
    assert pending[0]["person_id"] == pid
    # its own (brand-new) cluster identity stands until the suggestion is
    # confirmed — pending is an offer to reassign, not a hold.
    face2 = conn.execute(
        "SELECT person_id FROM faces WHERE file_id = ? AND provider_id = ?", (fid2, PROVIDER)
    ).fetchone()
    assert face2["person_id"] is not None
    assert face2["person_id"] != pid


def test_high_confidence_match_auto_attaches_even_to_named_person(conn):
    """Revised behavior: only similarity is what gates auto-attach vs. pending
    now — a near-identical face auto-attaches directly to a named person, no
    review needed, unlike the old named-person-always-pending rule."""
    fid = upsert_file(conn, "r.jpg", "photo", 100, 0.0, "h_r", True)
    conn.commit()
    _do_scan(conn, [FileFaces(file_id=fid, content_hash="h_r", decoded_ok=True, faces=[_fake_face(1, 0, 0)])], labels=[0])
    pid = conn.execute("SELECT id FROM persons WHERE provider_id = ?", (PROVIDER,)).fetchone()["id"]
    rename_person(conn, pid, "Carol")

    fid2 = upsert_file(conn, "r2.jpg", "photo", 100, 0.0, "h_r2", True)
    conn.execute("DELETE FROM scans")
    conn.commit()

    import time
    file_faces2 = [
        FileFaces(file_id=fid, content_hash="h_r", decoded_ok=True, faces=[_fake_face(1, 0, 0)]),
        FileFaces(file_id=fid2, content_hash="h_r2", decoded_ok=True, faces=[_fake_face(0.99, 0.01, 0)]),
    ]
    persist_face_scan(
        conn, scan_id="test-scan-2", provider_id=PROVIDER, file_faces=file_faces2,
        labels=np.array([0, 0]), owners=[0, 1],
        started_at=time.time() - 1, finished_at=time.time(),
        params={"provider_id": PROVIDER}, summary={"files": 2, "faces": 2, "people": 1},
        pending_for_named=True, new_file_ids={fid2},
    )

    pending = conn.execute("SELECT * FROM pending_matches WHERE decision IS NULL").fetchall()
    assert pending == []
    face2 = conn.execute(
        "SELECT person_id FROM faces WHERE file_id = ? AND provider_id = ?", (fid2, PROVIDER)
    ).fetchone()
    assert face2["person_id"] == pid


def test_rejected_pending_match_stays_suppressed_across_rescans(conn):
    """Fix 12: rejecting a pending match must survive a rescan of the same
    file, even though faces rows (and their ids) are wiped and recreated on
    every scan -- rejection is keyed by (content_hash, frame_no, person_id),
    not by face id.
    """
    fid = upsert_file(conn, "r.jpg", "photo", 100, 0.0, "hash_r", True)
    fid2 = upsert_file(conn, "r2.jpg", "photo", 100, 0.0, "hash_r2", True)
    conn.commit()

    # Scan 1: only r.jpg -> clusters into its own person, then gets named.
    _do_scan(conn, [FileFaces(file_id=fid, content_hash="hash_r", decoded_ok=True,
                               faces=[_fake_face(1, 0, 0)])], labels=[0])
    pid = conn.execute("SELECT id FROM persons WHERE provider_id = ?", (PROVIDER,)).fetchone()["id"]
    rename_person(conn, pid, "Carol")

    # Scan 2: r2.jpg appears for the first time, own cluster, moderately
    # similar to Carol (~0.71 — suggest band, not auto-attach) -> pending.
    conn.execute("DELETE FROM scans")
    conn.commit()
    file_faces = [
        FileFaces(file_id=fid, content_hash="hash_r", decoded_ok=True, faces=[_fake_face(1, 0, 0)]),
        FileFaces(file_id=fid2, content_hash="hash_r2", decoded_ok=True, faces=[_fake_face(0.7, 0.7, 0)]),
    ]
    persist_face_scan(
        conn, scan_id="s2", provider_id=PROVIDER, file_faces=file_faces,
        labels=np.array([0, 1]), owners=[0, 1],
        started_at=0.0, finished_at=1.0, params={"provider_id": PROVIDER}, summary={},
        pending_for_named=True, new_file_ids={fid2},
    )
    pending = conn.execute("SELECT * FROM pending_matches WHERE decision IS NULL").fetchall()
    assert len(pending) == 1
    conn.execute("UPDATE pending_matches SET decision = 'rejected' WHERE id = ?", (pending[0]["id"],))
    conn.commit()

    # Scan 3: rescan both files again with the same content. new_file_ids
    # includes fid2 again -- exactly what happens after its faces row gets
    # pruned as stale (fix 13) and the file is then re-seen. Without fix 12
    # this would re-propose the same, already-rejected suggestion.
    conn.execute("DELETE FROM scans")
    conn.commit()
    persist_face_scan(
        conn, scan_id="s3", provider_id=PROVIDER, file_faces=file_faces,
        labels=np.array([0, 1]), owners=[0, 1],
        started_at=1.0, finished_at=2.0, params={"provider_id": PROVIDER}, summary={},
        pending_for_named=True, new_file_ids={fid2},
    )

    pending_after = conn.execute("SELECT * FROM pending_matches WHERE decision IS NULL").fetchall()
    assert pending_after == [], "a rejected pending match was re-suggested after a rescan"

    # A rejected, never-durably-recorded suggestion means each full rescan
    # re-clusters this face into its own fresh Person_NNN — the specific id
    # isn't stable across rescans (documented ponytail tradeoff in
    # persist_face_scan), but it must never be blanked or silently pointed at
    # the rejected candidate.
    face_row = conn.execute(
        "SELECT person_id FROM faces WHERE file_id = ? AND provider_id = ?", (fid2, PROVIDER)
    ).fetchone()
    assert face_row["person_id"] is not None
    assert face_row["person_id"] != pid


# ---------------------------------------------------------------------------
# merge_suggestions (Phase 5)
# ---------------------------------------------------------------------------

def test_merge_suggestions_flags_near_duplicate_persons(conn):
    """Two persons with near-identical centroids are suggested for merge; a
    third, distant person pairs with neither."""
    fid1 = upsert_file(conn, "a.jpg", "photo", 100, 0.0, "h_a", True)
    fid2 = upsert_file(conn, "b.jpg", "photo", 100, 0.0, "h_b", True)
    fid3 = upsert_file(conn, "c.jpg", "photo", 100, 0.0, "h_c", True)
    conn.commit()
    file_faces = [
        FileFaces(file_id=fid1, content_hash="h_a", decoded_ok=True, faces=[_fake_face(1, 0, 0)]),
        FileFaces(file_id=fid2, content_hash="h_b", decoded_ok=True, faces=[_fake_face(0.98, 0.02, 0)]),
        FileFaces(file_id=fid3, content_hash="h_c", decoded_ok=True, faces=[_fake_face(0, 0, 1)]),
    ]
    # Forced into three separate persons (as a split-biased clustering would).
    _do_scan(conn, file_faces, labels=[0, 1, 2])

    sugg = merge_suggestions(conn, PROVIDER)
    assert len(sugg) == 1, "only the two near-identical red persons should be suggested"
    assert sugg[0].similarity > 0.9
    ids = {row["id"] for row in conn.execute(
        "SELECT id FROM persons WHERE provider_id = ? ORDER BY id LIMIT 2", (PROVIDER,)
    )}
    assert {sugg[0].person_a, sugg[0].person_b} == ids


def test_dismissed_merge_suggestion_is_excluded_and_survives_reorder(conn):
    """A dismissed pair never reappears, regardless of which id is passed
    first to dismiss_merge_suggestion (it normalizes to min/max)."""
    fid1 = upsert_file(conn, "a.jpg", "photo", 100, 0.0, "h_a", True)
    fid2 = upsert_file(conn, "b.jpg", "photo", 100, 0.0, "h_b", True)
    conn.commit()
    file_faces = [
        FileFaces(file_id=fid1, content_hash="h_a", decoded_ok=True, faces=[_fake_face(1, 0, 0)]),
        FileFaces(file_id=fid2, content_hash="h_b", decoded_ok=True, faces=[_fake_face(0.98, 0.02, 0)]),
    ]
    _do_scan(conn, file_faces, labels=[0, 1])

    sugg = merge_suggestions(conn, PROVIDER)
    assert len(sugg) == 1
    pid_a, pid_b = sugg[0].person_a, sugg[0].person_b

    dismiss_merge_suggestion(conn, pid_b, pid_a)  # reversed order on purpose

    assert merge_suggestions(conn, PROVIDER) == []


# ---------------------------------------------------------------------------
# person_media determinism
# ---------------------------------------------------------------------------

def test_person_media_picks_largest_bbox_face_per_file(conn):
    """Fix 14: person_media must deterministically return the largest-bbox
    face per file via a correlated subquery, not an undefined GROUP BY row
    selection.
    """
    fid = upsert_file(conn, "group.jpg", "photo", 100, 0.0, "h_g", True)
    conn.commit()

    # Smaller face inserted first, larger face of the same person second --
    # a MAX(id)-based selection would (incorrectly) prefer the larger id here
    # too, so also check with the order reversed for a real bbox-based check.
    small = CachedFace(frame_no=0, bbox=(0.0, 0.0, 10.0, 10.0), embedding=_embedding(1, 0, 0))
    large = CachedFace(frame_no=1, bbox=(0.0, 0.0, 50.0, 50.0), embedding=_embedding(0.99, 0.01, 0))
    file_faces = [FileFaces(file_id=fid, content_hash="h_g", decoded_ok=True, faces=[small, large])]
    persist_face_scan(
        conn, scan_id="s1", provider_id=PROVIDER, file_faces=file_faces,
        labels=np.array([0, 0]), owners=[0, 0],
        started_at=0.0, finished_at=1.0, params={"provider_id": PROVIDER}, summary={},
    )

    pid = conn.execute("SELECT id FROM persons WHERE provider_id = ?", (PROVIDER,)).fetchone()["id"]
    media = person_media(conn, pid)
    assert len(media) == 1  # one row per distinct file, not one per face
    area = (media[0].bbox[2] - media[0].bbox[0]) * (media[0].bbox[3] - media[0].bbox[1])
    assert area == 50.0 * 50.0, "did not pick the largest-bbox face for this file"


def test_person_media_collapses_byte_identical_copies(conn):
    """Two files with the same content_hash (a duplicate copy at a different
    path) collapse to one tile, keyed on the lexicographically-first path.
    """
    fid_a = upsert_file(conn, "b_copy.jpg", "photo", 100, 0.0, "same_hash", True)
    fid_b = upsert_file(conn, "a_original.jpg", "photo", 100, 0.0, "same_hash", True)
    conn.commit()

    file_faces = [
        FileFaces(file_id=fid_a, content_hash="same_hash", decoded_ok=True, faces=[_fake_face(1, 0, 0)]),
        FileFaces(file_id=fid_b, content_hash="same_hash", decoded_ok=True, faces=[_fake_face(0.99, 0.01, 0)]),
    ]
    persist_face_scan(
        conn, scan_id="s1", provider_id=PROVIDER, file_faces=file_faces,
        labels=np.array([0, 0]), owners=[0, 1],
        started_at=0.0, finished_at=1.0, params={"provider_id": PROVIDER}, summary={},
    )

    pid = conn.execute("SELECT id FROM persons WHERE provider_id = ?", (PROVIDER,)).fetchone()["id"]
    media = person_media(conn, pid)
    assert len(media) == 1, "byte-identical copies at different paths must collapse to one tile"
    assert media[0].path == "a_original.jpg", "must pick the lexicographically-first path deterministically"


def test_person_media_never_collapses_unhashed_files(conn):
    """Files with no content_hash (never dedupe-scanned) must never collapse
    into each other via the NULL-coalesce fallback key.
    """
    fid_a = upsert_file(conn, "one.jpg", "photo", 100, 0.0, None, True)
    fid_b = upsert_file(conn, "two.jpg", "photo", 100, 0.0, None, True)
    conn.commit()

    file_faces = [
        FileFaces(file_id=fid_a, content_hash="", decoded_ok=True, faces=[_fake_face(1, 0, 0)]),
        FileFaces(file_id=fid_b, content_hash="", decoded_ok=True, faces=[_fake_face(0.99, 0.01, 0)]),
    ]
    persist_face_scan(
        conn, scan_id="s1", provider_id=PROVIDER, file_faces=file_faces,
        labels=np.array([0, 0]), owners=[0, 1],
        started_at=0.0, finished_at=1.0, params={"provider_id": PROVIDER}, summary={},
    )

    pid = conn.execute("SELECT id FROM persons WHERE provider_id = ?", (PROVIDER,)).fetchone()["id"]
    media = person_media(conn, pid)
    assert len(media) == 2, "unhashed files must stay distinct tiles"


# ---------------------------------------------------------------------------
# set_primary_folder
# ---------------------------------------------------------------------------

def test_set_primary_folder_stores_path(conn):
    fid = upsert_file(conn, "a.jpg", "photo", 100, 0.0, "hash_a", True)
    conn.execute("INSERT INTO persons (auto_label, name, provider_id) VALUES ('Person_001', 'Alice', ?)", (PROVIDER,))
    conn.commit()
    pid = conn.execute("SELECT id FROM persons WHERE provider_id = ?", (PROVIDER,)).fetchone()["id"]

    assert set_primary_folder(conn, pid, "Family/Alice") is True
    row = conn.execute("SELECT primary_folder_path FROM persons WHERE id = ?", (pid,)).fetchone()
    assert row["primary_folder_path"] == "Family/Alice"

    summaries = list_person_summaries(conn, PROVIDER)
    assert summaries[0].primary_folder_path == "Family/Alice"


def test_set_primary_folder_clear_to_none(conn):
    conn.execute("INSERT INTO persons (auto_label, name, provider_id) VALUES ('Person_001', 'Bob', ?)", (PROVIDER,))
    conn.commit()
    pid = conn.execute("SELECT id FROM persons WHERE provider_id = ?", (PROVIDER,)).fetchone()["id"]

    set_primary_folder(conn, pid, "Family/Bob")
    assert set_primary_folder(conn, pid, None) is True
    row = conn.execute("SELECT primary_folder_path FROM persons WHERE id = ?", (pid,)).fetchone()
    assert row["primary_folder_path"] is None


def test_set_primary_folder_unknown_person_returns_false(conn):
    assert set_primary_folder(conn, 999, "Family/Nobody") is False


# ---------------------------------------------------------------------------
# person_placement_media (ADR-0010: placement-attributed, face-unmatched files)
# ---------------------------------------------------------------------------


def test_person_placement_media_returns_placed_but_unmatched(conn):
    # Dad/pic1 carries a real face -> becomes person A after the scan.
    fid1 = upsert_file(conn, "Dad/pic1.jpg", "photo", 100, 0.0, "h1", True)
    conn.commit()
    _do_scan(conn, [FileFaces(fid1, "h1", True, [_fake_face(1, 0, 0)])], labels=[0])
    # No-face files: one directly in Dad (placement), one nested (excluded),
    # one outside the bound folder (excluded).
    upsert_file(conn, "Dad/pic2.jpg", "photo", 100, 0.0, "h2", True)
    upsert_file(conn, "Dad/sub/pic3.jpg", "photo", 100, 0.0, "h3", True)
    upsert_file(conn, "Outside/pic4.jpg", "photo", 100, 0.0, "h4", True)
    conn.commit()

    person = list_person_summaries(conn, PROVIDER)[0]
    conn.execute(
        "INSERT INTO folder_bindings (folder_rel, kind, provider_id, created_at) "
        "VALUES ('Dad', 'person', ?, 0)",
        (PROVIDER,),
    )
    binding_id = conn.execute(
        "SELECT id FROM folder_bindings WHERE folder_rel='Dad'"
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO folder_binding_members (binding_id, person_id) VALUES (?, ?)",
        (binding_id, person.id),
    )
    conn.commit()

    placed = person_placement_media(conn, person.id)
    # Only the direct-child, face-unmatched file; the matched file (has a face
    # for this person), the nested file, and the outside file are all excluded.
    assert {p.path for p in placed} == {"Dad/pic2.jpg"}
    assert all(p.file_id != fid1 for p in placed)


def test_person_placement_media_unbound_person_is_empty(conn):
    fid = upsert_file(conn, "Loose/pic.jpg", "photo", 100, 0.0, "h", True)
    conn.commit()
    _do_scan(conn, [FileFaces(fid, "h", True, [_fake_face(0, 1, 0)])], labels=[0])
    person = list_person_summaries(conn, PROVIDER)[0]
    assert person_placement_media(conn, person.id) == []
