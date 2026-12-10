"""The hash a file was first recorded under is its identity: names, Nos and found faces are filed
by it, so no later read of the unchanged file may replace it with the other kind."""

from __future__ import annotations

from pathlib import Path

from mediamind.core import hashing, ingest
from mediamind.core.dedupe import find_duplicates
from mediamind.core.scanner import scan_folder
from mediamind.store.db import open_library_db


def _hash(conn, name: str) -> str:
    return conn.execute("SELECT content_hash FROM files WHERE path = ?", (name,)).fetchone()[0]


def test_a_large_videos_sampled_hash_survives_duplicates_and_re_reading(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(hashing, "SAMPLED_MIN_BYTES", 16)
    root = tmp_path / "lib"
    root.mkdir()
    (root / "a.mp4").write_bytes(b"video" * 1000)
    conn = open_library_db(root)
    try:
        files = {f.path.name: f for f in scan_folder(root)}
        ingest.ingest_file(conn, root, files["a.mp4"], warm_thumbnail=False)
        first = _hash(conn, "a.mp4")
        assert first.startswith("s1:")

        (root / "b.mp4").write_bytes(b"video" * 1000)  # same size, so Duplicates reads both in full
        groups = find_duplicates(list(scan_folder(root)), conn=conn, library_root=root)
        assert len(groups) == 1
        assert _hash(conn, "a.mp4") == first

        ingest.ingest_file(conn, root, files["a.mp4"], warm_thumbnail=False)
        assert _hash(conn, "a.mp4") == first
    finally:
        conn.close()
