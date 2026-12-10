"""A people scan saves twice: after its quick pass (so review can start) and at the end. The
second save must not delete a person it is about to give faces back to (2026-10-11: a 50-minute
vault scan failed at the finish with "FOREIGN KEY constraint failed")."""

from __future__ import annotations

import time
from pathlib import Path

import numpy as np

from mediamind.core.faces import teach

from mediamind.store.db import open_library_db
from mediamind.store.embeddings import CachedFace
from mediamind.store.persons import FileFaces, persist_face_scan, upsert_file

P = "fake"


def _save(conn, file_faces, labels):
    return persist_face_scan(
        conn, scan_id="s", provider_id=P, file_faces=file_faces, labels=np.array(labels, dtype=int),
        owners=list(range(len(labels))), started_at=time.time() - 1, finished_at=time.time(),
        params={"provider_id": P}, summary={"files": len(file_faces)})


def test_a_person_from_the_first_save_whose_faces_come_out_as_noise_keeps_them(tmp_path: Path):
    conn = open_library_db(tmp_path)
    emb = np.array([1.0, 0.0, 0.0], dtype=np.float32)
    ff = [FileFaces(file_id=upsert_file(conn, f"{i}.jpg", "photo", 1, 0.0, f"h{i}", True), content_hash=f"h{i}",
                    decoded_ok=True, faces=[CachedFace(frame_no=0, bbox=(0, 0, 50, 50), embedding=emb)])
          for i in range(2)]
    conn.commit()
    _save(conn, ff, [0, 0])                       # quick pass: one unnamed person, cluster bookkeeping
    person = conn.execute("SELECT id FROM persons").fetchone()["id"]

    _save(conn, ff, [-1, -1])                     # final pass: the same faces are noise this time

    assert {r["person_id"] for r in conn.execute("SELECT person_id FROM faces")} == {person}
    conn.close()


def test_a_rescan_does_not_give_back_a_name_taken_off(tmp_path: Path):
    conn = open_library_db(tmp_path)
    emb = np.array([1.0, 0.0, 0.0], dtype=np.float32)
    ff = [FileFaces(file_id=upsert_file(conn, "0.jpg", "photo", 1, 0.0, "h0", True), content_hash="h0",
                    decoded_ok=True, faces=[CachedFace(frame_no=0, bbox=(0, 0, 50, 50), embedding=emb)])]
    conn.commit()
    _save(conn, ff, [0])
    ana = conn.execute("SELECT id FROM persons").fetchone()["id"]
    conn.execute("UPDATE main.persons SET name = 'Ana' WHERE id = ?", (ana,))

    teach.not_person(conn, [conn.execute("SELECT id FROM faces").fetchone()["id"]])
    _save(conn, ff, [0])                          # the same face clusters to Ana again

    assert conn.execute("SELECT person_id FROM faces").fetchone()["person_id"] is None
    conn.close()
