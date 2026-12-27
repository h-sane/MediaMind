"""Moves and removals at the same time in one folder, and files MediaMind moved itself (the
maintainer, 2026-12-23): a delete never makes a move wait, a move changes only where a file is, and
nothing is read again because of it."""

from __future__ import annotations

import os
import threading
import time

import pytest

from conftest import insert
from mediamind.core import copy_sets, ingest, own_moves, placement, safety
from mediamind.core.file_claims import claim
from mediamind.core.jobs import JobManager
from mediamind.core.libraries import LibraryRegistry
from mediamind.core.scanner import KIND_IMAGE, ScannedFile
from mediamind.store import global_people as gp_store
from mediamind.store.db import open_library_db


@pytest.fixture(autouse=True)
def appdata(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))


def _twins(folder, middle: bytes = b""):
    """Two files of one size with the same start, middle and end; `middle` differs between them."""
    folder.mkdir(parents=True, exist_ok=True)
    data = bytearray(os.urandom(1 << 20))
    a, b = folder / "a.png", folder / "b.png"
    a.write_bytes(data)
    data[200_000:200_000 + len(middle)] = middle
    b.write_bytes(data)
    return a, b


def test_equal_slices_are_not_enough_to_delete_for_good(tmp_path):
    a, b = _twins(tmp_path / "x", b"other bytes")
    assert copy_sets.alike(a, b)  # the Recycle Bin gives it back
    assert not copy_sets.alike(a, b, permanent=True)
    same = _twins(tmp_path / "y")
    assert copy_sets.alike(*same, permanent=True)


def test_a_file_left_behind_on_slices_is_never_removed_on_them(tmp_path):
    a, b = _twins(tmp_path / "x", b"other bytes")
    dest = tmp_path / "KESTREL"
    dest.mkdir()
    os.rename(b, dest / "b.png")
    f = placement.NamedFile("lib", a.parent, 1, "a.png", {"kestrel": "Kestrel"}, size=a.stat().st_size,
                            content_hash=placement.hash_file(a))
    _, there = placement.already_there([placement.Placement(f, str(dest))])
    assert len(there) == 1 and not placement.safe_to_remove(there[0])


def test_a_removal_never_holds_its_folder():
    jm, go = JobManager(), threading.Event()
    jm._loop = type("Loop", (), {"call_soon_threadsafe": lambda *a: None})()
    jm.start("lib", "inbox-remove-copies", lambda ctx: go.wait(10) and {})
    try:
        assert jm.running_for("lib", "inbox-remove-copies") is not None
        assert jm.running_for("lib") is None
        jm.wait_until_free("lib", timeout=0)
    finally:
        go.set()


def test_claims_wait_for_the_file_and_only_for_it(tmp_path):
    order = []

    def second():
        with claim([tmp_path / "b.jpg"]):
            order.append("other file")
        with claim([tmp_path / "A.JPG" if os.name == "nt" else tmp_path / "a.jpg"]):
            order.append("same file")

    with claim([tmp_path / "a.jpg"]):
        t = threading.Thread(target=second)
        t.start()
        time.sleep(0.2)
        order.append("released")
    t.join(5)
    assert order == ["other file", "released", "same file"]


def test_two_removals_never_take_both_copies(tmp_path, monkeypatch):
    folder = tmp_path / "INBOX"
    a, b = _twins(folder)
    LibraryRegistry().add(folder)
    monkeypatch.setattr("send2trash.send2trash", os.unlink)
    monkeypatch.setattr(copy_sets, "_known", lambda *x: {os.path.normcase(str(p)) for p in (a, b)})
    real = copy_sets.alike
    monkeypatch.setattr(copy_sets, "alike", lambda *x: real(*x) and not time.sleep(0.2))
    target = lambda p: copy_sets.Target(str(p), 1 << 20)
    refused = []

    def remove(keep, gone):
        try:
            copy_sets.remove(folder, [target(keep)], [target(gone)])
        except copy_sets.Refused as e:
            refused.append(str(e))

    threads = [threading.Thread(target=remove, args=pair) for pair in ((a, b), (b, a))]
    [t.start() for t in threads]
    [t.join(120) for t in threads]
    assert a.exists() + b.exists() == 1
    assert len(refused) == 1


def test_files_copied_side_by_side_all_arrive_under_their_own_name(tmp_path, monkeypatch):
    monkeypatch.setattr(safety, "_same_volume", lambda a, b: False)
    monkeypatch.setattr("mediamind.core.drives.copies_at_once", lambda a, b: 4)
    ops, texts = [], set()
    for d in range(5):
        for n in range(4):
            f = tmp_path / f"src{d}" / f"{n}.jpg"
            f.parent.mkdir(exist_ok=True)
            f.write_text(f"{d}-{n}")
            texts.add(f"{d}-{n}")
            ops.append(safety.FileOp(f, tmp_path / "dst"))
    seen = []
    report = safety.execute(ops, tmp_path / "m.csv", on_progress=lambda d, t: seen.append(d))
    assert report.ok and seen == list(range(1, 21))
    assert {p.read_text() for p in (tmp_path / "dst").iterdir()} == texts and not any(op.source.exists() for op in ops)
    assert len((tmp_path / "m.csv").read_text().splitlines()) == 21


def test_the_index_follows_each_file_and_the_watcher_leaves_it_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(placement, "INDEX_EVERY_S", 0.0)
    source, home = tmp_path / "INBOX", tmp_path / "KESTREL"
    registry = LibraryRegistry()
    ids = {}
    for folder in (source, home):
        folder.mkdir()
        ids[folder] = registry.add(folder).id
    conn = open_library_db(source)
    moves = []
    for i in range(3):
        f = source / f"{i}.jpg"
        f.write_text(f"picture {i}")
        st = f.stat()
        fid = insert(conn, "INSERT INTO files (path, kind, size, mtime, content_hash) VALUES (?, 'image', ?, ?, ?)",
                     (f.name, st.st_size, st.st_mtime, f"hash{i}")).lastrowid
        moves.append(placement.Placement(placement.NamedFile(ids[source], source, fid, f.name, {"kestrel": "Kestrel"}), str(home)))
    conn.commit()
    conn.close()
    left = []

    def progress(done, total):
        c = open_library_db(source)
        left.append(c.execute("SELECT COUNT(*) FROM files WHERE path NOT LIKE '%/%'").fetchone()[0])
        c.close()

    gp = gp_store.open_global_db()
    assert placement.execute_moves(gp, registry, moves, label="test", on_progress=progress)["moved"] == 3
    gp.close()
    assert left == [3, 2, 1, 0]
    landed = [str(home / f"{i}.jpg") for i in range(3)]
    new = home / "new.jpg"
    new.write_text("from somewhere else")
    assert own_moves.news([*landed, str(new)]) == [str(new)]
    assert own_moves.news(landed) == []
    (home / "1.jpg").write_text("edited by the user afterwards")
    assert own_moves.news(landed) == [landed[1]]


def test_the_deepest_folder_owns_a_path(tmp_path):
    from types import SimpleNamespace

    from mediamind.store.fingerprints import _library_of, _roots

    roots = _roots([SimpleNamespace(id=n, root=tmp_path / p) for n, p in (("a", "A"), ("ab", "A/B"), ("other", "AB"))])
    owner = lambda p: _library_of(str(tmp_path / p), roots)
    assert [owner(p) for p in ("A/x.jpg", "A/B/c/x.jpg", "A/B", "AB/x.jpg", "C/x.jpg")] == ["a", "ab", "ab", "other", None]


def test_a_date_rounded_by_a_vault_is_the_same_date(tmp_path):
    f = tmp_path / "a.jpg"
    f.write_text("x")
    conn = open_library_db(tmp_path)
    insert(conn, "INSERT INTO files (path, kind, size, mtime, content_hash, phash) VALUES ('a.jpg', 'image', 1, 1000.1234567, 'h', 'p')")
    conn.commit()
    look = lambda at: ingest.lookup_file_cache(conn, tmp_path, ScannedFile(path=f, kind=KIND_IMAGE, size=1, mtime=at))
    assert look(1000.123).content_hash == "h" and look(1001.123) is None
    conn.close()


def test_every_job_says_where_it_works_and_for_whom(tmp_path):
    from mediamind.api.models import job_snapshot

    jm = JobManager()
    jm._loop = type("Loop", (), {"call_soon_threadsafe": lambda *a: None})()
    jm.folder_of = {"lib": "C:/BANDS"}.get
    done = lambda ctx: {}
    assert job_snapshot(jm.run_sync("lib", "teach-sort", done)).folder == "C:/BANDS"
    job = jm.run_sync("", "video-fingerprints", done, where=tmp_path)  # no library of its own
    assert job_snapshot(job).folder == str(tmp_path)
    moving = jm.run_sync("lib", "people-move", lambda ctx: ctx.report_progress(1, 2, "moving", folder="C:/OTHER") or {},
                         folder=tmp_path / "sub", person="Kestrel")
    assert (job_snapshot(moving).folder, job_snapshot(moving).person) == ("C:/OTHER", "Kestrel")
