"""Phase 2 — IngestWorker: queue coalescing, batching, backpressure, and
exclusive-job deferral.

Driven deterministically against injected fakes: a fake `ingest_path`-shaped
callable, no real face model, and no real watchdog observer. Internal methods
(`enqueue` / `_drain_up_to` / `_process_batch` / `_by_library` / `_requeue`)
are called directly rather than spinning the background thread, so nothing
here depends on timing.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from pathlib import Path

import pytest

from mediamind.core.ingest_worker import IngestWorker
from mediamind.core.jobs import JobManager
from mediamind.core.libraries import LibraryRegistry


def _registry(tmp_path: Path):
    reg = LibraryRegistry(registry_path=tmp_path / "libraries.json")
    lib_dir = tmp_path / "lib"
    lib_dir.mkdir()
    lib = reg.add(lib_dir)
    return reg, lib.id


def test_enqueue_coalesces_duplicate_paths(tmp_path: Path) -> None:
    reg, lib_id = _registry(tmp_path)
    w = IngestWorker(reg, JobManager())
    w.enqueue(lib_id, ["a.jpg", "b.jpg", "a.jpg"])
    assert w.queue_size == 2


def test_enqueue_noop_when_disabled(tmp_path: Path) -> None:
    """The worker must default to not enqueueing anything unless the
    auto-ingest setting is on — checked at enqueue() itself, not just by the
    watcher, so any caller gets the same gate."""
    reg, lib_id = _registry(tmp_path)
    w = IngestWorker(reg, JobManager(), enabled=lambda: False)
    w.enqueue(lib_id, ["a.jpg"])
    assert w.queue_size == 0


def test_batch_of_n_calls_ingest_fn_n_times(tmp_path: Path) -> None:
    reg, lib_id = _registry(tmp_path)
    calls: list[Path] = []

    def fake_ingest(conn, root, path, *, provider, provider_id, warm_thumbnail):
        calls.append(path)

    w = IngestWorker(reg, JobManager(), ingest_fn=fake_ingest)
    paths = [f"{i}.jpg" for i in range(5)]
    w.enqueue(lib_id, paths)

    batch = w._drain_up_to(64)
    assert len(batch) == 5
    for library_id, group in w._by_library(batch).items():
        w._process_batch(library_id, group)

    assert len(calls) == 5


def test_a_copies_only_folder_never_loads_or_passes_the_face_model(tmp_path: Path) -> None:
    reg, lib_id = _registry(tmp_path)
    seen: list[tuple] = []

    def fake_ingest(conn, root, path, *, provider, provider_id, warm_thumbnail):
        seen.append((provider, provider_id))

    w = IngestWorker(reg, JobManager(), provider_factory=lambda: pytest.fail("model loaded"),
                     provider_id="fake", ingest_fn=fake_ingest)
    reg.set_watched(lib_id, True)
    w._process_batch(lib_id, ["a.jpg"])
    reg.set_watched(lib_id, True, faces=True)
    w._process_batch(lib_id, ["b.jpg"])
    assert seen[0] == (None, None)
    assert seen[1][0] is not None and seen[1][1] == "fake"


def test_a_watched_folder_inside_another_keeps_its_own_faces_switch(tmp_path: Path) -> None:
    """The watcher reports Family's files under the outer folder; Family's switch still decides."""
    reg, lib_id = _registry(tmp_path)
    family = tmp_path / "lib" / "Family"
    family.mkdir()
    child = reg.add(family)
    reg.set_watched(lib_id, True)  # copies only
    reg.set_watched(child.id, True, faces=True)
    seen: dict[str, str | None] = {}

    def fake_ingest(conn, root, path, *, provider, provider_id, warm_thumbnail):
        seen[path.name] = provider_id

    w = IngestWorker(reg, JobManager(), provider_factory=lambda: pytest.fail("model loaded"),
                     provider_id="fake", ingest_fn=fake_ingest)
    w._process_batch(lib_id, [str(tmp_path / "lib" / "a.jpg"), str(family / "b.jpg")])
    assert seen == {"a.jpg": None, "b.jpg": "fake"}
    assert (reg.faces_watched(family / "x" / "c.jpg"), reg.faces_watched(tmp_path / "elsewhere.jpg")) == (True, False)


def test_batch_size_caps_a_single_drain(tmp_path: Path) -> None:
    reg, lib_id = _registry(tmp_path)
    w = IngestWorker(reg, JobManager())
    w.enqueue(lib_id, [f"{i}.jpg" for i in range(10)])
    first = w._drain_up_to(4)
    assert len(first) == 4
    assert w.queue_size == 6


def test_queue_overflow_drops_with_warn(tmp_path: Path, caplog) -> None:
    reg, lib_id = _registry(tmp_path)
    w = IngestWorker(reg, JobManager())
    w._MAX_QUEUE = 3  # instance override; keeps the test from enqueueing 20,000 paths
    with caplog.at_level(logging.WARNING, logger="mediamind.ingest_worker"):
        w.enqueue(lib_id, ["a.jpg", "b.jpg", "c.jpg", "d.jpg", "e.jpg"])
    assert w.queue_size == 3
    assert w.dropped_count == 2
    assert "dropping" in caplog.text


def test_a_bad_file_does_not_kill_the_rest_of_the_batch(tmp_path: Path) -> None:
    reg, lib_id = _registry(tmp_path)
    calls: list[Path] = []

    def flaky_ingest(conn, root, path, **kw):
        if str(path).endswith("bad.jpg"):
            raise RuntimeError("boom")
        calls.append(path)

    w = IngestWorker(reg, JobManager(), ingest_fn=flaky_ingest)
    w.enqueue(lib_id, ["a.jpg", "bad.jpg", "c.jpg"])
    batch = w._drain_up_to(64)
    for library_id, group in w._by_library(batch).items():
        w._process_batch(library_id, group)
    assert len(calls) == 2


def test_exclusive_active_job_defers_rather_than_racing(tmp_path: Path) -> None:
    reg, lib_id = _registry(tmp_path)
    jm = JobManager()
    jm.set_event_loop(asyncio.new_event_loop())  # avoid "no event loop in thread" noise from _worker
    calls: list[Path] = []

    def fake_ingest(conn, root, path, **kw):
        calls.append(path)

    w = IngestWorker(reg, jm, ingest_fn=fake_ingest)
    w.enqueue(lib_id, ["a.jpg"])

    # A real exclusive job, so running_for()/EXCLUSIVE_JOB_TYPES sees it exactly
    # as the worker would in production.
    release = threading.Event()
    jm.start(lib_id, "organize-execute", lambda ctx: release.wait(5) and {})

    deadline = time.monotonic() + 2.0
    while jm.running_for(lib_id) is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert jm.running_for(lib_id) is not None, "exclusive job never reached running state"

    batch = w._drain_up_to(64)
    for library_id, group in w._by_library(batch).items():
        assert w._exclusive_active(library_id)
        w._requeue(library_id, group)

    release.set()
    assert calls == []  # never ingested while the exclusive job was active
    assert w.queue_size == 1  # requeued, not dropped


def test_new_files_are_not_read_while_a_user_waits(tmp_path: Path) -> None:
    reg, lib_id = _registry(tmp_path)
    jm = JobManager()
    calls: list[Path] = []
    w = IngestWorker(reg, jm, ingest_fn=lambda conn, root, path, **kw: calls.append(path))
    w._DEFER_BACKOFF_S = 0.05
    jm._user_waits[lib_id] = time.monotonic() + 1.0
    w.start()
    try:
        w.enqueue(lib_id, ["a.jpg"])
        time.sleep(0.5)
        assert calls == []  # kept for later, not dropped: it comes below
        deadline = time.monotonic() + 10
        while not calls and time.monotonic() < deadline:
            time.sleep(0.05)
        assert len(calls) == 1
    finally:
        w.stop()


# What these are about is the order of things. Making the index on a disk that stands still for a
# second at every forced write (met on GitHub's Windows computers) alone takes over 5 s.
SLOW_DISK_S = 60


def test_a_picture_never_waits_behind_a_video(tmp_path: Path) -> None:
    reg, lib_id = _registry(tmp_path)
    reading, release, seen = threading.Event(), threading.Event(), threading.Event()

    def fake_ingest(conn, root, path, **kwargs):
        if path.suffix == ".mp4":
            reading.set()
            release.wait(3 * SLOW_DISK_S)
        else:
            seen.set()

    w = IngestWorker(reg, JobManager(), ingest_fn=fake_ingest)
    w.start()
    try:
        w.enqueue(lib_id, ["long.mp4"])
        assert reading.wait(SLOW_DISK_S)
        w.enqueue(lib_id, ["new.jpg"])
        assert seen.wait(SLOW_DISK_S), "the picture waited for the video"  # still being read: not released
    finally:
        release.set()
        w.stop()


def test_a_picture_is_indexed_while_a_video_in_the_same_folder_has_its_faces_read(
        tmp_path: Path, monkeypatch, caplog) -> None:
    """The real per-file pipeline: neither lane may hold the folder index locked while it works."""
    from mediamind.core import ingest
    from types import SimpleNamespace
    from mediamind.store.db import open_library_db

    reg, lib_id = _registry(tmp_path)
    root = reg.get(lib_id).root
    reg.set_watched(lib_id, True, faces=True)
    (root / "long.mp4").write_bytes(b"video" * 100)
    (root / "new.jpg").write_bytes(b"picture" * 100)
    reading, release = threading.Event(), threading.Event()

    def slow_faces(scanned, provider):
        if scanned.path.suffix == ".mp4":
            reading.set()
            release.wait(3 * SLOW_DISK_S)
        return SimpleNamespace(decoded_ok=True, faces=[])

    class Provider:
        def prepare(self):
            pass

    monkeypatch.setattr(ingest, "extract_file_faces", slow_faces)
    w = IngestWorker(reg, JobManager(), provider_factory=Provider, provider_id="fake")

    def indexed(name: str) -> bool:
        conn = open_library_db(root)
        try:
            return conn.execute("SELECT 1 FROM files WHERE path = ?", (name,)).fetchone() is not None
        finally:
            conn.close()

    w.start()
    try:
        w.enqueue(lib_id, [str(root / "long.mp4")])
        assert reading.wait(SLOW_DISK_S)
        started = time.monotonic()
        w.enqueue(lib_id, [str(root / "new.jpg")])
        while not indexed("new.jpg") and time.monotonic() - started < SLOW_DISK_S:
            time.sleep(0.05)
        assert indexed("new.jpg"), "the picture waited for the video"  # still being read: not released
    finally:
        release.set()
        w.stop()
    assert "locked" not in caplog.text and "ingest: failed" not in caplog.text


def test_two_copies_read_at_once_are_flagged_once(tmp_path: Path) -> None:
    from mediamind.store.db import open_library_db

    reg, lib_id = _registry(tmp_path)
    root = reg.get(lib_id).root
    names = [f"copy{n}.mp4" for n in range(8)]
    for name in names:
        (root / name).write_bytes(b"same video" * 1000)
    w = IngestWorker(reg, JobManager())
    w._process_batch(lib_id, [str(root / name) for name in names])
    conn = open_library_db(root)
    try:
        pairs = {(r[0], r[1]) for r in conn.execute("SELECT path, match_path FROM duplicate_flags")}
        assert conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 8
    finally:
        conn.close()
    assert pairs and not any((b, a) in pairs for a, b in pairs)
