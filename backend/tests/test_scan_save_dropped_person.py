"""A scan's save never asks "is this X?" about a person the same save just dropped.

An unnamed person whom no face matched this round is deleted; a new face that only looked
somewhat like them (a suggestion, not a match) then pointed its question at a deleted row, and
the whole save failed on the foreign key (2026-12-01, a folder of videos read for the first time).
"""

from __future__ import annotations

import time

import numpy as np

from mediamind.config import library_data_dir
from mediamind.store.db import library_db_path, open_db
from mediamind.store.embeddings import CachedFace
from mediamind.store.persons import FileFaces, persist_face_scan, upsert_file

PROVIDER = "test-provider"


def test_a_suggestion_for_a_dropped_person_is_not_asked(tmp_path):
    conn = open_db(library_db_path(library_data_dir(tmp_path)))
    old = np.array([1.0, 0.0, 0.0], dtype=np.float32)
    conn.execute("INSERT INTO persons (auto_label, name, provider_id, centroid) VALUES ('Person 1', NULL, ?, ?)",
                 (PROVIDER, old.tobytes()))
    fid = upsert_file(conn, "clip.mp4", "video", 100, 0.0, "h_clip", True)
    conn.commit()

    # cos 0.7 to the old person: above the suggestion line, below an automatic match
    new = np.array([0.7, np.sqrt(1 - 0.49), 0.0], dtype=np.float32)
    result = persist_face_scan(
        conn, scan_id="s1", provider_id=PROVIDER,
        file_faces=[FileFaces(file_id=fid, content_hash="h_clip", decoded_ok=True,
                              faces=[CachedFace(frame_no=0, bbox=(0, 0, 64, 64), embedding=new)])],
        labels=np.array([0]), owners=[0], started_at=time.time() - 1, finished_at=time.time(),
        params={"provider_id": PROVIDER}, summary={}, pending_for_named=True, new_file_ids={fid},
    )

    assert conn.execute("SELECT COUNT(*) FROM faces").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM pending_matches").fetchone()[0] == 0
    assert result is not None
    conn.close()
