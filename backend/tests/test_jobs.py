"""Tests for the in-process JobManager."""

from __future__ import annotations

import asyncio
import os
import threading
import time
from pathlib import Path

import pytest

from mediamind.core.jobs import WAITING, FolderBusy, FolderTaken, Job, JobManager


def _make_manager() -> JobManager:
    """Create a JobManager wired to a real event loop."""
    loop = asyncio.new_event_loop()
    jm = JobManager()
    jm.set_event_loop(loop)
    # Run the loop in a background thread so call_soon_threadsafe works.
    t = threading.Thread(target=loop.run_forever, daemon=True)
    t.start()
    return jm


def _wait_for(job: Job, states: set[str], timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while job.state not in states:
        if time.monotonic() > deadline:
            raise TimeoutError(f"Job stuck in state {job.state!r}")
        time.sleep(0.01)


# ---------------------------------------------------------------------------
# State machine
# ---------------------------------------------------------------------------

def test_successful_job_reaches_succeeded():
    jm = _make_manager()
    job = jm.start("lib1", "dedupe", lambda ctx: {"groups": 0})
    _wait_for(job, {"succeeded"})
    assert job.state == "succeeded"
    assert job.result == {"groups": 0}
    assert job.finished_at is not None


def test_start_defaults_triggered_by_to_user():
    jm = _make_manager()
    job = jm.start("lib1", "dedupe", lambda ctx: {"groups": 0})
    assert job.triggered_by == "user"


def test_start_accepts_watcher_trigger():
    jm = _make_manager()
    job = jm.start("lib1", "dedupe", lambda ctx: {"groups": 0}, triggered_by="watcher")
    assert job.triggered_by == "watcher"


def test_failed_job_captures_error():
    jm = _make_manager()

    def bad_runner(ctx):
        raise ValueError("boom")

    job = jm.start("lib1", "dedupe", bad_runner)
    _wait_for(job, {"failed"})
    assert job.state == "failed"
    assert "boom" in job.error
    assert job.finished_at is not None


def test_cancelled_job_reaches_cancelled():
    done = threading.Event()

    def slow_runner(ctx):
        for _ in range(1000):
            if ctx.cancelled():
                return {}
            time.sleep(0.001)
        return {"groups": 99}

    jm = _make_manager()
    job = jm.start("lib1", "dedupe", slow_runner)
    _wait_for(job, {"running"})
    jm.cancel(job.id)
    _wait_for(job, {"cancelled"})
    assert job.state == "cancelled"
    assert job.result is None


def test_one_running_job_per_library():
    barrier = threading.Barrier(2)

    def blocking_runner(ctx):
        barrier.wait(timeout=5)
        while not ctx.cancelled():
            time.sleep(0.005)
        return {}

    jm = _make_manager()
    job = jm.start("lib1", "dedupe", blocking_runner)
    _wait_for(job, {"running"})
    assert jm.running_for("lib1") is not None
    barrier.wait(timeout=5)
    jm.cancel(job.id)


def test_running_for_type_filter():
    """Same-type jobs are reported as active; different types are not."""

    def blocking_runner(ctx):
        while not ctx.cancelled():
            time.sleep(0.005)
        return {}

    jm = _make_manager()
    job = jm.start("lib1", "dedupe", blocking_runner)
    _wait_for(job, {"running"})
    assert jm.running_for("lib1") is not None            # no filter: any type matches
    assert jm.running_for("lib1", "dedupe") is not None  # same type matches
    assert jm.running_for("lib1", "faces") is None       # different type does not
    assert jm.running_for("lib2", "dedupe") is None      # different library
    jm.cancel(job.id)
    _wait_for(job, {"cancelled"})


def test_running_for_includes_queued_jobs():
    """A job that has not flipped to 'running' yet still blocks a double-submit."""
    jm = JobManager()
    jm._jobs["j1"] = Job(id="j1", library_id="lib1", type="dedupe", state="queued")
    assert jm.running_for("lib1") is not None
    assert jm.running_for("lib1", "dedupe") is not None
    assert jm.running_for("lib1", "faces") is None


def test_cancel_idempotent_on_terminal_job():
    jm = _make_manager()
    job = jm.start("lib1", "dedupe", lambda ctx: {})
    _wait_for(job, {"succeeded"})
    assert jm.cancel(job.id) is False  # already terminal


def test_cancel_unknown_job_returns_false():
    jm = _make_manager()
    assert jm.cancel("nonexistent") is False


# ---------------------------------------------------------------------------
# Cancelled vs no-results distinction
# ---------------------------------------------------------------------------

def test_cancelled_result_is_none_not_empty_dict():
    """A cancelled job must set result=None, not the runner's empty return value."""
    finished = threading.Event()

    def runner(ctx):
        ctx._cancel.set()  # self-cancel immediately
        return {}           # find_duplicates returns [] on cancel; runner returns {}

    jm = _make_manager()
    job = jm.start("lib1", "dedupe", runner)
    _wait_for(job, {"cancelled"})
    assert job.result is None


# ---------------------------------------------------------------------------
# Progress reporting
# ---------------------------------------------------------------------------

def test_progress_updates_job_fields():
    reported = []

    def runner(ctx):
        ctx.report_progress(5, 100, "hashing")
        time.sleep(0.05)
        ctx.report_progress(100, 100, "done")
        return {}

    jm = _make_manager()
    job = jm.start("lib1", "dedupe", runner)
    _wait_for(job, {"succeeded"})
    assert job.done == 100
    assert job.total == 100


# ---------------------------------------------------------------------------
# Active-jobs snapshot
# ---------------------------------------------------------------------------

def test_active_jobs_excludes_terminal():
    jm = _make_manager()
    job = jm.start("lib1", "dedupe", lambda ctx: {})
    _wait_for(job, {"succeeded"})
    assert job not in jm.active_jobs()


def test_user_action_waits_out_background_ingest_but_not_a_user_job():
    jm = JobManager()

    def background():
        with jm.mark_busy("lib", "ingest"):
            time.sleep(0.5)

    t = threading.Thread(target=background)
    t.start()
    time.sleep(0.05)
    assert jm.running_for("lib") is not None
    jm.wait_until_free("lib", timeout=5)  # waited for the ingest to end
    t.join()

    with jm.mark_busy("lib", "people-move"):
        jm._USER_JOB_SECONDS = 0.3
        start = time.monotonic()
        with pytest.raises(FolderBusy):  # which the app answers by asking again
            jm.wait_until_free("lib", timeout=60)
        assert time.monotonic() - start < 2  # no request sits there for the length of a move


def test_background_work_never_refuses_a_user_for_good():
    """What it says is "ask again", and nothing new starts in that folder while someone waits."""
    jm = JobManager()
    with jm.mark_busy("lib", "ingest"):
        assert not jm.user_waits("lib")
        with pytest.raises(FolderBusy):
            jm.wait_until_free("lib", timeout=0)
    assert jm.user_waits("lib") and not jm.user_waits("other")
    jm.wait_until_free("lib", timeout=0)


# ---------------------------------------------------------------------------
# Queue for long scans (docs/WORK_SCHEDULING.md)
# ---------------------------------------------------------------------------

def _held(gate: threading.Event):
    """A runner that keeps running until `gate` is set."""
    def runner(ctx):
        while not gate.is_set() and not ctx.cancelled():
            time.sleep(0.01)
        return {}
    return runner


def _stays(job: Job, state: str, seconds: float = 0.3) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        assert job.state == state, f"expected {state!r}, got {job.state!r}"
        time.sleep(0.02)


def test_a_second_scan_on_the_same_drive_waits_and_starts_when_the_first_ends():
    jm = _make_manager()
    gate = threading.Event()
    first = jm.start("a", "dedupe", _held(gate), where=Path("D:/one"))
    _wait_for(first, {"running"})
    second = jm.start("b", "dedupe", lambda ctx: {}, where=Path("D:/two"))
    _stays(second, "queued")
    assert second.phase == "waiting"
    gate.set()
    _wait_for(second, {"succeeded"})


@pytest.mark.skipif(os.name != "nt", reason="drive letters exist only on Windows")
def test_scans_on_different_drives_run_at_once():
    jm = _make_manager()
    gate = threading.Event()
    first = jm.start("a", "dedupe", _held(gate), where=Path("D:/one"))
    second = jm.start("b", "dedupe", _held(gate), where=Path("E:/two"))
    _wait_for(first, {"running"})
    _wait_for(second, {"running"})
    gate.set()


def test_only_one_face_scan_runs_in_the_whole_app():
    jm = _make_manager()
    gate = threading.Event()
    first = jm.start("a", "faces", _held(gate), where=Path("D:/one"))
    _wait_for(first, {"running"})
    second = jm.start("b", "faces", lambda ctx: {}, where=Path("E:/two"))
    _stays(second, "queued")
    gate.set()
    _wait_for(second, {"succeeded"})


def test_a_short_user_action_runs_at_once_during_a_scan():
    jm = _make_manager()
    gate = threading.Event()
    scan = jm.start("a", "faces", _held(gate), where=Path("D:/one"))
    _wait_for(scan, {"running"})
    sort = jm.start("a", "teach-sort", lambda ctx: {})
    _wait_for(sort, {"succeeded"})
    gate.set()


def test_a_waiting_scan_does_not_block_a_move_and_waits_for_it():
    jm = _make_manager()
    gate, move_gate = threading.Event(), threading.Event()
    other = jm.start("x", "dedupe", _held(gate), where=Path("D:/x"))
    _wait_for(other, {"running"})
    scan = jm.start("a", "dedupe", lambda ctx: {}, where=Path("D:/a"))
    _stays(scan, "queued", 0.1)
    assert jm.running_for("a") is None  # the waiting scan doesn't refuse the user's move
    assert jm.running_for("a", "dedupe") is scan  # but a second scan of it is still refused
    move = jm.start("a", "people-move", _held(move_gate))
    _wait_for(move, {"running"})
    gate.set()
    _stays(scan, "queued")  # the drive is free now, but the move works on its folder
    move_gate.set()
    _wait_for(scan, {"succeeded"})


def test_user_scans_go_before_watcher_scans_that_waited_longer():
    jm = _make_manager()
    gate = threading.Event()
    order: list[str] = []
    first = jm.start("a", "dedupe", _held(gate), where=Path("D:/a"))
    _wait_for(first, {"running"})
    watcher = jm.start("w", "dedupe", lambda ctx: order.append("watcher") or {}, triggered_by="watcher", where=Path("D:/w"))
    time.sleep(0.05)
    user = jm.start("u", "dedupe", lambda ctx: order.append("user") or {}, where=Path("D:/u"))
    _stays(watcher, "queued", 0.1)
    gate.set()
    _wait_for(watcher, {"succeeded"})
    _wait_for(user, {"succeeded"})
    assert order == ["user", "watcher"]


def test_cancelling_a_waiting_scan_ends_it_without_running_and_releases_run_sync():
    jm = _make_manager()
    gate = threading.Event()
    ran: list[bool] = []
    first = jm.start("a", "faces", _held(gate), where=Path("D:/a"))
    _wait_for(first, {"running"})
    result: list[Job] = []
    waiter = threading.Thread(target=lambda: result.append(
        jm.run_sync("b", "faces", lambda ctx: ran.append(True) or {}, where=Path("E:/b"))))
    waiter.start()
    deadline = time.monotonic() + 2
    while not jm.active_jobs() or len(jm.active_jobs()) < 2:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    queued = next(j for j in jm.active_jobs() if j.library_id == "b")
    assert jm.cancel(queued.id)
    waiter.join(2)
    assert not waiter.is_alive()
    assert result[0].state == "cancelled" and not ran
    gate.set()


@pytest.mark.skipif(os.name != "nt", reason="drive letters exist only on Windows")
def test_a_drive_is_classified_once_whatever_folder_asks(monkeypatch):
    from mediamind.core import drives

    calls: list[str] = []
    monkeypatch.setattr(drives, "_workers_by_drive", {})
    monkeypatch.setattr(drives, "_drive_kind", lambda path, key: calls.append(key) or "hdd")
    assert drives.read_workers(r"D:\a\one.jpg") == drives.HDD_READERS
    assert drives.read_workers(r"d:\b\two.jpg") == drives.HDD_READERS
    assert calls == ["D:"]
    assert drives.drive_key(r"\\Server\Share\x") == r"\\server\share"


def test_a_silent_job_is_logged_with_where_it_is(monkeypatch, caplog):
    monkeypatch.setattr("mediamind.core.jobs._STALL_SECONDS", 0.2)

    def stuck_on_this_line(ctx):
        ctx.report_progress(1, 2, "detecting")
        time.sleep(0.8)
        return {}

    loop = asyncio.new_event_loop()
    try:
        manager = JobManager()
        manager.set_event_loop(loop)
        with caplog.at_level("WARNING", logger="mediamind.jobs"):
            manager.run_sync("lib", "faces", stuck_on_this_line)
    finally:
        loop.close()
    assert "reported nothing" in caplog.text and "stuck_on_this_line" in caplog.text


def test_a_planned_job_has_one_percentage_that_never_goes_back():
    """A scan reports each inner step from zero; the whole job must still only move forward."""
    from mediamind.core.jobs import Job, JobContext

    job = Job(id="j", library_id="l", type="faces", state="running")
    ctx = JobContext(job, threading.Event(), None, None)
    ctx.set_plan([("read", {"reading": 1}), ("faces", {"detecting": 3})])
    ctx.set_plan([("ignored", {"x": 1})])  # the outer plan stands
    seen = []
    for done, total, phase in ((5, 10, "reading"), (0, 0, "detecting"), (1, 4, "detecting"),
                               (0, 9, "reading"), (2, 3, "reviewable"), (4, 4, "detecting")):
        ctx.report_progress(done, total, phase)
        seen.append((job.step, job.percent))
    assert job.steps == ["read", "faces"]
    assert seen == [(0, 12.5), (1, 25.0), (1, 43.75), (1, 43.75), (1, 43.75), (1, 100.0)]


def test_moves_queue_for_their_folders_in_the_order_asked():
    """None is refused: each waits for what works in one of its folders, and for the ones asked before
    it; one in another folder starts at once. Two never share a folder, however close together."""
    jm = _make_manager()
    go, order, running, most = threading.Event(), [], [], []

    def work(name):
        def run(ctx):
            running.append(name)
            most.append(len([n for n in running if n != "other"]))
            if name == "first":
                go.wait(5)
            order.append(name)
            running.remove(name)
            return {}
        return run

    first = jm.start("a", "people-move", work("first"))
    both = jm.start("", "people-move", work("both"), takes=("a", "b"))
    last = jm.start("b", "organize-execute", work("last"))
    other = jm.start("c", "people-move", work("other"))
    assert [j.phase == WAITING for j in (first, both, last, other)] == [False, True, True, False]
    assert jm.running_for("b") is None  # one in line keeps nobody off the folder
    with pytest.raises(FolderTaken):
        with jm.mark_busy("a", "global-move-execute"):
            pass
    go.set()
    for job in (first, both, last, other):
        assert jm._done_events[job.id].wait(5) and job.state == "succeeded"
    assert [n for n in order if n != "other"] == ["first", "both", "last"] and max(most) == 1


def test_a_move_in_line_can_be_cancelled_and_waits_for_arrivals_too():
    jm = _make_manager()
    with jm.mark_busy("lib", "ingest"):
        moved = []
        gone = jm.start("lib", "people-move", lambda ctx: moved.append("gone") or {})
        kept = jm.start("lib", "people-move", lambda ctx: moved.append("kept") or {})
        assert gone.phase == kept.phase == WAITING
        jm.cancel(gone.id)
        assert jm._done_events[gone.id].wait(5) and gone.state == "cancelled"
        assert jm.user_waits("lib") and moved == []
    assert jm._done_events[kept.id].wait(5) and moved == ["kept"]
