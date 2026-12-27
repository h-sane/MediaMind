"""No fingerprint is lost or overlooked on a busy computer: a copy of its file would never be noticed."""

import sqlite3
import threading
from pathlib import Path

from conftest import insert, make_image

from mediamind.core.libraries import LibraryRegistry
from mediamind.store import fingerprints, global_people
from mediamind.store.db import open_library_db

HASH = "a" * 32


def _stored() -> dict[str, str]:
    gp = global_people.open_global_db()
    try:
        return {Path(r["path"]).name: r["content_hash"] for r in gp.execute("SELECT path, content_hash FROM fingerprints")}
    finally:
        gp.close()


def test_a_copy_check_waits_for_what_another_thread_is_writing(tmp_path, monkeypatch):
    global_people.open_global_db().close()
    real, writing, go = global_people.open_global_db, threading.Event(), threading.Event()

    def slow():
        writing.set()
        go.wait(10)
        return real()

    monkeypatch.setattr(fingerprints.gp_store, "open_global_db", slow)
    monkeypatch.setattr(fingerprints, "_FLUSH_SECONDS", 0)
    seen = []

    def check():
        fingerprints.flush()  # what arrivals.check_copies does before it looks
        seen.append(fingerprints._buffer == [] and go.is_set())

    writer = threading.Thread(target=fingerprints.note, args=(tmp_path, tmp_path / "a.jpg", HASH, 5, None))
    checker = threading.Thread(target=check)
    writer.start()
    assert writing.wait(10)
    checker.start()
    checker.join(0.3)
    assert checker.is_alive() and not seen  # not "nothing to write, so all is there"
    go.set()
    writer.join(10)
    checker.join(10)
    monkeypatch.undo()
    assert seen == [True]


def test_rows_that_found_the_index_busy_are_written_later(tmp_path, monkeypatch):
    real = global_people.open_global_db
    monkeypatch.setattr(fingerprints, "_FLUSH_SECONDS", 3600)
    fingerprints.note(tmp_path, tmp_path / "a.jpg", HASH, 5, None)

    def busy():
        fingerprints._buffer.append((str(tmp_path), str(tmp_path / "a.jpg"), "b" * 32, 6, None))  # changed meanwhile
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(fingerprints.gp_store, "open_global_db", busy)
    fingerprints.flush()  # never raises: a scan goes on
    monkeypatch.setattr(fingerprints.gp_store, "open_global_db", real)
    assert _stored() == {}
    monkeypatch.setattr(fingerprints, "_FLUSH_SECONDS", 0)
    fingerprints.note(tmp_path, tmp_path / "b.jpg", HASH, 5, None)
    assert _stored() == {}  # not again at once: every file read would wait for the same busy index
    monkeypatch.setattr(fingerprints, "_not_before", 0.0)
    fingerprints.note(tmp_path, tmp_path / "c.jpg", HASH, 5, None)
    assert _stored() == {"a.jpg": "b" * 32, "b.jpg": HASH, "c.jpg": HASH}


def test_what_an_ended_engine_had_not_written_is_added_at_the_next_start(tmp_path):
    folder = tmp_path / "Pictures"
    make_image(folder / "a.jpg", (9, 9, 9))
    registry = LibraryRegistry()
    registry.add(folder)
    conn = open_library_db(folder)
    insert(conn, "INSERT INTO files (path, kind, size, mtime, content_hash) VALUES ('a.jpg', 'image', 5, 1.0, ?)", (HASH,))
    conn.commit()
    conn.close()
    assert _stored() == {}
    fingerprints.backfill(registry.list())
    assert _stored() == {"a.jpg": HASH}


def test_a_new_file_that_met_a_busy_index_is_saved_later(tmp_path, monkeypatch):
    """It was given up on, and only the next start of the engine found it."""
    from mediamind.core import ingest
    from mediamind.store import db

    folder = tmp_path / "Pictures"
    picture = make_image(folder / "a.jpg", (9, 9, 9))
    LibraryRegistry().add(folder)
    conn, other = open_library_db(folder), open_library_db(folder)
    conn.execute("PRAGMA busy_timeout = 50")
    other.execute("BEGIN IMMEDIATE")
    monkeypatch.setattr(db.time, "sleep", lambda seconds: other.rollback())
    ingest.ingest_path(conn, folder, picture, provider=None, provider_id=None)
    assert conn.execute("SELECT path FROM files").fetchone()["path"] == "a.jpg"
    conn.close()
    other.close()


def test_an_older_look_at_the_names_never_replaces_a_newer_one(tmp_path, monkeypatch):
    """Two refreshes at once: the one that read first must not save last."""
    from mediamind.core import example_cache

    monkeypatch.setattr(example_cache, "reads_unified", lambda: False)  # the one index keeps no copy
    names, saved, first_read, go = ["old"], [], threading.Event(), threading.Event()

    def look_then_save(gp, library_id, conn):
        seen = list(names)
        if not first_read.is_set():
            first_read.set()
            go.wait(10)
        saved[:] = seen

    monkeypatch.setattr(example_cache, "_refresh_library", look_then_save)
    store = sqlite3.connect(":memory:", check_same_thread=False)
    threads = [threading.Thread(target=example_cache.refresh_library, args=(store, "lib", None)) for _ in range(2)]
    threads[0].start()
    assert first_read.wait(10)
    names.append("Willow")
    threads[1].start()
    threads[1].join(0.3)
    go.set()
    [t.join(10) for t in threads]
    assert saved == ["old", "Willow"]


def test_a_kept_list_of_names_is_read_again_in_the_background(monkeypatch):
    from mediamind.core import example_cache

    done = threading.Event()
    monkeypatch.setattr(example_cache, "_memo", {})
    monkeypatch.setattr(example_cache, "_moment", lambda: 7)
    monkeypatch.setattr(example_cache, "_read_app_examples", lambda provider: done.set() or ["Ana"])
    example_cache._refresh_aside(("here", "p"), "p")
    assert done.wait(10)
    for _ in range(100):
        if example_cache._memo and not example_cache._refreshing:
            break
        threading.Event().wait(0.05)
    assert example_cache._memo == {("here", "p"): (7, ["Ana"])} and not example_cache._refreshing
