from mediamind.core.scanner import scan_folder
from mediamind.store import fingerprints, renamed
from mediamind.store.db import open_library_db
from mediamind.core.ingest import store_file_cache


def test_fingerprints_are_noted_after_the_index_is_committed(tmp_path, monkeypatch):
    root = tmp_path / "lib"
    (root / "a").mkdir(parents=True)
    for name in ("one.jpg", "two.jpg"):
        (root / "a" / name).write_bytes(name.encode())
    conn = open_library_db(root)
    for f in scan_folder(root):
        store_file_cache(conn, root, f, "hash-" + f.path.name, None)
    (root / "a").rename(root / "b")
    pending = []
    monkeypatch.setattr(fingerprints, "note", lambda *a: pending.append(conn.in_transaction))
    renamed.adopt_renamed(conn, root, list(scan_folder(root)))
    conn.close()
    assert pending == [False, False]
