"""Settled-file detection and catch-up (WATCHDOG_PLAN W2): a changed file is reported only
once its size is steady and it opens; a watched folder is compared with its index once when
it starts being watched and again whenever its root comes back."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

from mediamind.core import watcher as watcher_mod
from mediamind.core import watcher_settle
from mediamind.core.libraries import LibraryRegistry
from mediamind.core.watcher import LibraryWatcher, _WatchdogHandler
from mediamind.store.db import open_library_db


def _setup(tmp_path: Path):
    (tmp_path / "lib").mkdir()
    reg = LibraryRegistry(registry_path=tmp_path / "libraries.json")
    lib = reg.add(tmp_path / "lib")
    reg.set_watched(lib.id, True)
    now = [100.0]
    fired: list[tuple[str, list[str]]] = []
    w = LibraryWatcher(reg, on_change=lambda l, paths: fired.append((l.id, paths)), clock=lambda: now[0])
    return reg, lib, w, now, fired


def _index(lib, rows: list[tuple[str, int, float]]) -> None:
    conn = open_library_db(lib.root)
    try:
        for rel, size, mtime in rows:
            conn.execute("INSERT INTO files (path, kind, size, mtime) VALUES (?, 'image', ?, ?)", (rel, size, mtime))
        conn.commit()
    finally:
        conn.close()


def test_a_growing_file_waits_and_a_steady_one_is_reported_once(tmp_path: Path) -> None:
    reg, lib, w, now, fired = _setup(tmp_path)
    f = lib.root / "big.mp4"
    f.write_bytes(b"x" * 10)
    path = str(f)
    w._settle.hold(lib.id, [path])

    w._deliver_settled()
    now[0] += 1.5
    f.write_bytes(b"x" * 20)  # still being written
    w._deliver_settled()
    now[0] += 1.5  # 3 s since first seen, but only 1.5 s since the last growth
    w._deliver_settled()
    assert fired == []

    now[0] += 1.0  # steady for 2.5 s
    w._deliver_settled()
    assert fired == [(lib.id, [path])]
    now[0] += 10
    w._deliver_settled()
    assert len(fired) == 1


def test_a_file_deleted_while_waiting_is_dropped(tmp_path: Path) -> None:
    reg, lib, w, now, fired = _setup(tmp_path)
    f = lib.root / "gone.jpg"
    f.write_bytes(b"x")
    w._settle.hold(lib.id, [str(f)])
    w._deliver_settled()
    os.remove(f)
    now[0] += 5
    w._deliver_settled()
    f.write_bytes(b"x")  # same name back later: not remembered
    now[0] += 5
    w._deliver_settled()
    assert fired == []


def test_a_file_locked_by_its_writer_waits_until_it_opens(tmp_path: Path, monkeypatch) -> None:
    reg, lib, w, now, fired = _setup(tmp_path)
    f = lib.root / "copying.jpg"
    f.write_bytes(b"x")
    w._settle.hold(lib.id, [str(f)])
    w._deliver_settled()

    def locked(*a, **k):
        raise PermissionError("in use by another process")

    monkeypatch.setattr(watcher_settle, "open", locked, raising=False)
    now[0] += 5
    w._deliver_settled()
    assert fired == []

    monkeypatch.undo()
    now[0] += 1
    w._deliver_settled()
    assert fired == [(lib.id, [str(f)])]


def test_native_events_go_through_the_settle_check(tmp_path: Path) -> None:
    reg, lib, w, now, fired = _setup(tmp_path)
    f = lib.root / "new.jpg"
    f.write_bytes(b"x")
    w._mark_dirty(lib.id, str(f))
    with w._native_lock:
        w._native_dirty[lib.id][str(f)] -= 10  # debounce elapsed
    w._flush_native()
    assert fired == []  # debounced, but not yet steady for 2 s
    now[0] += 2.5
    w._flush_native()
    assert fired == [(lib.id, [str(f)])]


def test_poll_results_go_through_the_settle_check(tmp_path: Path) -> None:
    reg, lib, w, now, fired = _setup(tmp_path)
    w.poll_once()  # baseline
    f = lib.root / "b.jpg"
    f.write_bytes(b"y")
    w.poll_once()
    assert [x.id for x in w.poll_once()] == [lib.id]
    w._settle.hold(lib.id, w._last_delta[lib.id])  # what the loop does with a fired poll
    w._deliver_settled()
    assert fired == []
    now[0] += 2.5
    w._deliver_settled()
    assert [Path(p).name for _, ps in fired for p in ps] == ["b.jpg"]


def test_partial_download_is_ignored_and_the_final_rename_is_reported(tmp_path: Path) -> None:
    reg, lib, w, now, fired = _setup(tmp_path)
    h = _WatchdogHandler(w, lib)
    part = str(lib.root / "pic.jpg.crdownload")
    final = str(lib.root / "pic.jpg")
    h.on_created(SimpleNamespace(src_path=part, is_directory=False))
    h.on_modified(SimpleNamespace(src_path=part, is_directory=False))
    assert w._native_dirty == {}
    h.on_moved(SimpleNamespace(src_path=part, dest_path=final, is_directory=False))
    assert list(w._native_dirty[lib.id]) == [final]


def test_catch_up_reports_new_and_changed_files_but_not_known_ones(tmp_path: Path) -> None:
    reg, lib, w, now, fired = _setup(tmp_path)
    (lib.root / "known.jpg").write_bytes(b"k")
    (lib.root / "edited.jpg").write_bytes(b"e" * 5)
    st = os.stat(lib.root / "known.jpg")
    _index(lib, [("known.jpg", st.st_size, st.st_mtime), ("edited.jpg", 3, 1.0)])
    (lib.root / "sub").mkdir()
    (lib.root / "sub" / "while_closed.jpg").write_bytes(b"n")
    (lib.root / "notes.txt").write_text("not media")

    w._catch_up(lib)
    assert lib.id in w._caught_up
    w._deliver_settled()  # first sighting of each size
    now[0] += 2.5
    w._deliver_settled()
    reported = sorted(Path(p).name for _, ps in fired for p in ps)
    assert reported == ["edited.jpg", "while_closed.jpg"]


def test_catch_up_does_nothing_for_a_library_that_was_never_scanned(tmp_path: Path) -> None:
    reg, lib, w, now, fired = _setup(tmp_path)
    (lib.root / "old.jpg").write_bytes(b"o")
    w._catch_up(lib)
    now[0] += 5
    w._deliver_settled()
    assert fired == []
    assert lib.id in w._caught_up


def test_catch_up_runs_once_then_again_after_the_root_comes_back(tmp_path: Path, monkeypatch) -> None:
    reg, lib, w, now, fired = _setup(tmp_path)
    started: list[str] = []
    monkeypatch.setattr(w, "_start_catch_up", lambda l: started.append(l.id))
    reachable = [True]
    monkeypatch.setattr(watcher_mod, "is_root_reachable", lambda root: reachable[0])

    w._ensure_catch_up(w._watched())
    assert started == [lib.id]
    w._ensure_catch_up(w._watched())
    assert started == [lib.id]  # already running: never two at once

    w._catching.discard(lib.id)
    w._caught_up.add(lib.id)  # finished
    w._ensure_catch_up(w._watched())
    assert started == [lib.id]

    reachable[0] = False
    w._ensure_catch_up(w._watched())
    reachable[0] = True
    w._ensure_catch_up(w._watched())
    assert started == [lib.id, lib.id]


def test_a_catch_up_that_cannot_reach_the_folder_retries_a_minute_later(tmp_path: Path, monkeypatch) -> None:
    reg, lib, w, now, fired = _setup(tmp_path)
    monkeypatch.setattr(watcher_mod, "catch_up_delta", lambda root: None)
    started: list[str] = []
    monkeypatch.setattr(w, "_start_catch_up", lambda l: started.append(l.id))
    w._catch_up(lib)
    assert lib.id not in w._caught_up
    w._ensure_catch_up(w._watched())
    assert started == []
    now[0] += 61
    w._ensure_catch_up(w._watched())
    assert started == [lib.id]


def test_turning_the_watch_off_forgets_catch_up_and_waiting_files(tmp_path: Path, monkeypatch) -> None:
    reg, lib, w, now, fired = _setup(tmp_path)
    monkeypatch.setattr(w, "_start_catch_up", lambda l: None)
    w._observer = None
    w._ensure_watches()
    w._caught_up.add(lib.id)
    (lib.root / "a.jpg").write_bytes(b"a")
    w._settle.hold(lib.id, [str(lib.root / "a.jpg")])
    reg.set_watched(lib.id, False)
    w._ensure_watches()
    assert lib.id not in w._caught_up
    now[0] += 5
    w._deliver_settled()
    assert fired == []
