"""One answer of "who is in which file" is shared by a burst of reads and dropped at a write."""

from __future__ import annotations

from pathlib import Path

from mediamind.core import placement
from mediamind.store.db import library_db_path, open_db
from mediamind.store.persons import upsert_file
from conftest import insert


def test_burst_of_reads_shares_one_answer_and_a_write_drops_it(tmp_path: Path, monkeypatch):
    conn = open_db(library_db_path(tmp_path))
    ana = insert(conn, "INSERT INTO persons (auto_label, name, provider_id) VALUES ('P1', 'Ana', 'fake')").lastrowid
    fid = upsert_file(conn, "a.jpg", "image", 10, 0.0, "h", True)
    insert(conn, "INSERT INTO faces (file_id, provider_id, frame_no, bbox_x1, bbox_y1, bbox_x2, bbox_y2, embedding, person_id)"
                 " VALUES (?, 'fake', 0, 0, 0, 1, 1, ?, ?)", (fid, b"\x00" * 8, ana))
    conn.commit()
    reads = []
    real = placement._read_named_files
    monkeypatch.setattr(placement, "_read_named_files", lambda *a: reads.append(1) or real(*a))
    monkeypatch.setattr(placement, "_NAMED_TTL_SECONDS", 2.0)
    placement.forget_named_files("lib")

    first = placement._named_files(conn, "lib", tmp_path)
    second = placement._named_files(conn, "lib", tmp_path)
    assert len(first) == 1 and second == first and len(reads) == 1

    placement.forget_named_files("lib")
    placement._named_files(conn, "lib", tmp_path)
    assert len(reads) == 2

    # A finished job may have written to any folder.
    placement.forget_named_files()
    placement._named_files(conn, "lib", tmp_path)
    assert len(reads) == 3
