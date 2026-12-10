"""A duplicate scan reuses what a scan of an inner folder worked out, and keeps what it reads."""

from mediamind.core import dedupe
from mediamind.core.libraries import LibraryRegistry
from mediamind.core.scanner import scan_folder
from mediamind.store.db import open_library_db, reads_unified


def _scan(root, **kwargs):
    conn = open_library_db(root)
    try:
        return dedupe.find_duplicates(list(scan_folder(root)), conn=conn, library_root=root, **kwargs)
    finally:
        conn.close()


def test_an_inner_folders_scan_is_not_read_again(tmp_path, monkeypatch):
    import numpy as np
    from PIL import Image

    inner = tmp_path / "top" / "inner"
    inner.mkdir(parents=True)
    pixels = np.random.default_rng(3).integers(0, 255, (64, 64, 3), dtype=np.uint8)
    for name in ("a.png", "b.png"):
        Image.fromarray(pixels).save(inner / name)
    registry = LibraryRegistry()
    registry.add(inner)
    registry.add(inner.parent)
    assert len(_scan(inner)) == 1

    def no_read(*args):
        raise AssertionError("read a file that was already known")

    monkeypatch.setattr(dedupe, "hash_bytes", no_read)
    monkeypatch.setattr(dedupe, "hash_file", no_read)
    assert len(_scan(inner.parent)) == 1


def test_a_cancelled_scan_keeps_what_it_read(tmp_path):
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        (tmp_path / name).write_bytes(b"same size bytes")
    assert _scan(tmp_path, should_cancel=lambda: True) == []
    conn = open_library_db(tmp_path)
    assert conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] >= 1
    conn.close()


def test_video_fingerprints_are_lent_by_an_inner_folder(tmp_path):
    from mediamind.core import hash_reuse
    from mediamind.store.duplicates import store_video_signatures

    inner = tmp_path / "top" / "inner"
    inner.mkdir(parents=True)
    video = inner / "a.mp4"
    video.write_bytes(b"v")
    registry = LibraryRegistry()
    registry.add(inner)
    registry.add(inner.parent)
    stat = video.stat()
    conn = open_library_db(inner)
    store_video_signatures(conn, [("a.mp4", stat.st_size, stat.st_mtime, "fingerprint")])
    conn.close()
    lent = hash_reuse.borrowed_signatures(inner.parent, [(video, stat.st_size, stat.st_mtime)])
    assert lent == ({} if reads_unified() else {video: "fingerprint"})
