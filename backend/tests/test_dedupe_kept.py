"""A duplicate scan keeps what it reads, even when it is cut off."""

from mediamind.core import dedupe
from mediamind.core.scanner import scan_folder
from mediamind.store.db import open_library_db


def _scan(root, **kwargs):
    conn = open_library_db(root)
    try:
        return dedupe.find_duplicates(list(scan_folder(root)), conn=conn, library_root=root, **kwargs)
    finally:
        conn.close()


def test_a_cancelled_scan_keeps_what_it_read(tmp_path):
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        (tmp_path / name).write_bytes(b"same size bytes")
    assert _scan(tmp_path, should_cancel=lambda: True) == []
    conn = open_library_db(tmp_path)
    assert conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] >= 1
    conn.close()
