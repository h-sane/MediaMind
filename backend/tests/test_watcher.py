"""Phase 8 (poll) + Phase 2/V4 (native events) watcher: change detection,
debounce, baseline behaviour, and the delta the callback now receives.

`on_change` is now `Callable[[Library, list[str]], None]` — the callback gets
the changed paths, not just "this library changed" (core/ingest_worker.py's
`enqueue()` needs the paths). Kept deterministic: no real watchdog Observer
thread is spun up here (that's OS-timing-dependent and slow); the native-event
tests drive the debounce buffer directly via `_mark_dirty`/`_flush_native`,
and the scheduling-fallback test monkeypatches `Observer.schedule` to fail
synchronously rather than relying on a real unsupported filesystem.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from PIL import Image

from mediamind.core.libraries import LibraryRegistry
from mediamind.core.watcher import LibraryWatcher, Observer, _DiscoveryHandler


def _registry(tmp_path: Path, watched: bool = True) -> LibraryRegistry:
    reg = LibraryRegistry(registry_path=tmp_path / "libraries.json")
    lib = reg.add(tmp_path / "lib")
    reg.set_watched(lib.id, watched)
    return reg


def test_baseline_then_debounced_fire(tmp_path: Path) -> None:
    lib_dir = tmp_path / "lib"
    lib_dir.mkdir()
    (lib_dir / "a.jpg").write_bytes(b"x")

    reg = _registry(tmp_path)
    w = LibraryWatcher(reg, on_change=lambda lib, paths: None)

    # First poll only baselines the pre-existing file — nothing is "new".
    assert w.poll_once() == []

    # A new file appears: first poll after it sees a change but waits (debounce).
    (lib_dir / "b.jpg").write_bytes(b"y")
    assert w.poll_once() == []
    # Stable across the next poll → fires exactly once.
    fired = w.poll_once()
    lib_id = reg.list()[0].id
    assert [lib.id for lib in fired] == [lib_id]
    # The delta captured for the fired library is exactly the new file.
    assert len(w._last_delta[lib_id]) == 1
    assert w._last_delta[lib_id][0].endswith("b.jpg")
    # No further change → no more fires.
    assert w.poll_once() == []


def test_non_media_change_does_not_fire(tmp_path: Path) -> None:
    lib_dir = tmp_path / "lib"
    lib_dir.mkdir()
    reg = _registry(tmp_path)
    w = LibraryWatcher(reg, on_change=lambda lib, paths: None)
    assert w.poll_once() == []

    (lib_dir / "notes.txt").write_text("hi")
    assert w.poll_once() == []
    assert w.poll_once() == []  # a non-media file never counts as new media


def test_native_schedule_failure_falls_back_to_poll(tmp_path: Path, monkeypatch) -> None:
    """A root where `watchdog` can't schedule a native watch (e.g. some
    network drives) keeps working via the original poll-diff path, with the
    same delta contract."""
    monkeypatch.setattr(
        Observer, "schedule", lambda self, *a, **k: (_ for _ in ()).throw(OSError("no native support"))
    )
    lib_dir = tmp_path / "lib"
    lib_dir.mkdir()
    reg = _registry(tmp_path)
    lib_id = reg.list()[0].id
    fired: list[tuple[str, list[str]]] = []
    w = LibraryWatcher(reg, on_change=lambda lib, paths: fired.append((lib.id, paths)))
    w._observer = Observer()  # no .start() — no real thread, keeps this deterministic

    w._ensure_watches()
    assert lib_id not in w._native_roots  # scheduling failed -> fell back to poll

    assert w.poll_once() == []  # baseline
    (lib_dir / "b.jpg").write_bytes(b"y")
    assert w.poll_once() == []
    settled = w.poll_once()
    assert [lib.id for lib in settled] == [lib_id]
    assert w._last_delta[lib_id][0].endswith("b.jpg")


def test_native_flush_debounces_before_delivering(tmp_path: Path) -> None:
    lib_dir = tmp_path / "lib"
    lib_dir.mkdir()
    reg = _registry(tmp_path)
    lib = reg.list()[0]
    fired: list[tuple[str, list[str]]] = []
    w = LibraryWatcher(reg, on_change=lambda l, paths: fired.append((l.id, paths)), settle_seconds=0)

    Image.new("RGB", (8, 8)).save(lib_dir / "new.jpg")
    changed_path = str(lib_dir / "new.jpg")
    w._mark_dirty(lib.id, changed_path)
    w._flush_native()
    assert fired == []  # event just landed — still inside the debounce window

    # Simulate the debounce window having elapsed (no real sleep needed).
    with w._native_lock:
        w._native_dirty[lib.id][changed_path] = time.monotonic() - 10
    w._flush_native()
    assert fired == [(lib.id, [changed_path])]


def test_native_flush_drops_events_of_a_folder_no_longer_watched(tmp_path: Path) -> None:
    (tmp_path / "lib").mkdir()
    reg = _registry(tmp_path)
    lib = reg.list()[0]
    fired: list[tuple[str, list[str]]] = []
    w = LibraryWatcher(reg, on_change=lambda l, paths: fired.append((l.id, paths)))

    changed_path = str(tmp_path / "lib" / "new.jpg")
    w._mark_dirty(lib.id, changed_path)
    reg.set_watched(lib.id, False)  # turned off while the event waited out its debounce
    with w._native_lock:
        w._native_dirty[lib.id][changed_path] = time.monotonic() - 10
    w._flush_native()
    assert fired == []


# ---------------------------------------------------------------------------
# Tier-3 ("system" mode) discovery: drive-root watch scheduling + handler
# ---------------------------------------------------------------------------


class _FakeObserver:
    """Deterministic stand-in for `watchdog.observers.Observer` — schedule/
    unschedule bookkeeping only, no real OS watch, no background thread.
    `Observer.schedule`'s real return value (an opaque `ObservedWatch`) is
    only ever passed back into `unschedule`, so any unique token works."""

    def __init__(self) -> None:
        self.scheduled: list[tuple[str, str]] = []  # (path, token)
        self.unscheduled: list[str] = []

    def schedule(self, handler, path, recursive=True):
        token = f"watch:{path}"
        self.scheduled.append((path, token))
        return token

    def unschedule(self, watch):
        self.unscheduled.append(watch)
        self.scheduled = [(p, t) for p, t in self.scheduled if t != watch]


def test_only_watched_folders_are_watched(tmp_path: Path) -> None:
    """2026-10-04 (WATCHDOG_PLAN D1): a folder that was only scanned is not watched; 127
    recursive watches, 52 on the vault, were the cost of watching every scanned folder."""
    (tmp_path / "lib").mkdir()
    reg = _registry(tmp_path, watched=False)
    lib = reg.list()[0]
    w = LibraryWatcher(reg, on_change=lambda lib, paths: None, mode=lambda: "off")
    w._observer = _FakeObserver()
    w._ensure_watches()
    assert w._observer.scheduled == []
    assert w._drive_watches == {}

    reg.set_watched(lib.id, True)
    w._ensure_watches()
    assert [p for p, _ in w._observer.scheduled] == [str(lib.root)]

    reg.set_watched(lib.id, False)  # Stop watching: the OS watch is removed, not just muted
    w._ensure_watches()
    assert w._observer.scheduled == []
    assert lib.id not in w._native_roots


def test_a_watched_folder_inside_a_watched_folder_gets_no_second_watch(tmp_path: Path) -> None:
    (tmp_path / "lib" / "sub").mkdir(parents=True)
    reg = _registry(tmp_path)
    parent = reg.list()[0]
    child = reg.add(tmp_path / "lib" / "sub")
    reg.set_watched(child.id, True)
    w = LibraryWatcher(reg, on_change=lambda lib, paths: None)
    w._observer = _FakeObserver()
    w._ensure_watches()
    assert [p for p, _ in w._observer.scheduled] == [str(parent.root)]  # the parent's watch covers sub

    reg.set_watched(parent.id, False)  # the child keeps its own mark and is watched on its own
    w._ensure_watches()
    assert [p for p, _ in w._observer.scheduled] == [str(child.root)]


def test_unwatched_folder_is_never_polled(tmp_path: Path) -> None:
    (tmp_path / "lib").mkdir()
    reg = _registry(tmp_path, watched=False)
    w = LibraryWatcher(reg, on_change=lambda lib, paths: None)
    w.poll_once()
    assert w._snapshots == {}


def test_mode_system_schedules_drive_root_watches(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("mediamind.core.watcher.fixed_drive_roots", lambda: ["C:\\", "D:\\"])
    (tmp_path / "lib").mkdir()
    reg = _registry(tmp_path)
    w = LibraryWatcher(reg, on_change=lambda lib, paths: None, mode=lambda: "system")
    w._observer = _FakeObserver()
    w._ensure_watches()
    assert set(w._drive_watches.keys()) == {"C:\\", "D:\\"}
    assert {p for p, _ in w._observer.scheduled} >= {"C:\\", "D:\\"}


def test_mode_change_away_from_system_unschedules_drive_watches(tmp_path: Path, monkeypatch) -> None:
    roots = ["C:\\"]
    monkeypatch.setattr("mediamind.core.watcher.fixed_drive_roots", lambda: roots)
    current_mode = "system"
    (tmp_path / "lib").mkdir()
    reg = _registry(tmp_path)
    w = LibraryWatcher(reg, on_change=lambda lib, paths: None, mode=lambda: current_mode)
    w._observer = _FakeObserver()
    w._ensure_watches()
    assert "C:\\" in w._drive_watches

    current_mode = "libraries"  # simulate a later settings change, no restart
    w._ensure_watches()
    assert w._drive_watches == {}
    assert w._observer.unscheduled  # actually told the observer to stop watching


def test_discovery_handler_rejects_extra_tier3_exclusions(tmp_path: Path) -> None:
    (tmp_path / "lib").mkdir()
    reg = _registry(tmp_path)
    w = LibraryWatcher(reg, on_change=lambda lib, paths: None, mode=lambda: "system")
    handler = _DiscoveryHandler(w)

    noisy = tmp_path / "Users" / "me" / "AppData" / "Local" / "Temp" / "photo.jpg"
    handler._record(str(noisy), is_directory=False)
    assert w._discovery_dirty == {}


def test_discovery_handler_skips_paths_under_registered_library(tmp_path: Path) -> None:
    (tmp_path / "lib").mkdir()
    reg = _registry(tmp_path)  # registers tmp_path / "lib"
    fired: list[str] = []
    w = LibraryWatcher(
        reg,
        on_change=lambda lib, paths: None,
        mode=lambda: "system",
        on_discovery=lambda folder: fired.append(folder),
    )
    handler = _DiscoveryHandler(w)

    inside = tmp_path / "lib" / "sub" / "photo.jpg"
    handler._record(str(inside), is_directory=False)
    assert w._discovery_dirty == {}

    # A path outside any registered library and outside the Tier-3 extra
    # exclusions (pytest's own tmp_path lives under .../AppData/Local/Temp,
    # which the exclusion set would itself reject, so this uses an unrelated
    # synthetic path instead — `_record` never touches the filesystem).
    outside = Path("D:/OtherFolder/photo.jpg")
    handler._record(str(outside), is_directory=False)
    assert str(outside.parent) in w._discovery_dirty

    with w._discovery_lock:
        w._discovery_dirty[str(outside.parent)] = time.monotonic() - 10
    w._flush_discovery()
    assert fired == [str(outside.parent)]


def test_a_root_busy_at_first_is_watched_natively_once_it_answers_never_re_walked(tmp_path: Path, monkeypatch) -> None:
    """2026-09-28: a vault folder whose first probe timed out (the vault was busy with
    another scan) fell back to polling for the whole session: all its files were re-listed
    every 8 seconds over the vault, and folder views elsewhere on it froze."""
    from mediamind.core import reachability

    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "a.jpg").write_bytes(b"x")
    reg = _registry(tmp_path)
    lib = reg.list()[0]
    w = LibraryWatcher(reg, on_change=lambda lib, paths: None)
    w._observer = _FakeObserver()

    reachability._cache[str(lib.root)] = (time.monotonic(), False)  # the timed-out probe
    w._ensure_watches()
    assert w._observer.scheduled == []
    w.poll_once()
    assert lib.id not in w._snapshots  # not walked while it doesn't answer

    reachability._cache[str(lib.root)] = (time.monotonic(), True)
    w._ensure_watches()
    assert [p for p, _ in w._observer.scheduled] == [str(lib.root)]
    w.poll_once()
    assert lib.id not in w._snapshots  # natively watched: never walked


def _catch_up(tmp_path, monkeypatch, before=(), after=(), moved=()):
    """A watch turned on between the files of `before` and `after`, listed only once all are there."""
    from mediamind.core import watcher

    root = tmp_path / "Inbox"
    root.mkdir()
    reg = LibraryRegistry(tmp_path / "libs.json")
    lib = reg.add(root)
    monkeypatch.setattr(watcher, "catch_up_delta", lambda r: sorted(str(f) for f in r.iterdir()))
    for name in before:
        (root / name).write_bytes(b"x")
    time.sleep(0.2)
    reg.set_watched(lib.id, True, faces=True)
    w = LibraryWatcher(reg, on_change=lambda lib, paths: None)
    for name in after:
        (root / name).write_bytes(b"x")
        os.utime(root / name, (1.0, 1.0))  # a copy keeps its old date
    monkeypatch.setattr(w, "_start_catch_up", lambda lib: None)
    w._ensure_watches()
    handler = watcher._WatchdogHandler(w, lib)
    for name in moved:  # from elsewhere on the drive: it keeps the day it was made
        handler.on_moved(type("Moved", (), {"dest_path": str(root / name), "is_directory": False}))
    return w, lib, root


def test_a_file_that_lands_before_the_watch_has_listed_its_folder_is_a_new_one(tmp_path, monkeypatch):
    """It was taken for an old one a first scan had not reached, and never filed by itself."""
    w, lib, root = _catch_up(tmp_path, monkeypatch, before=["old.jpg", "moved in.jpg"], after=["new.jpg"], moved=["moved in.jpg"])
    w._catch_up(lib)
    files = [str(f) for f in root.iterdir()]
    assert w.take_caught_up(files) == {os.path.normcase(str(root / "old.jpg"))}
    assert set(w._settle.held()) == set(files)  # all of them are read


def test_a_file_of_a_folder_that_was_left_out_is_not_a_new_one(tmp_path, monkeypatch):
    w, lib, root = _catch_up(tmp_path, monkeypatch, after=["while left out.jpg"])
    time.sleep(0.2)
    w.look_again()
    w._catch_up(lib)
    assert len(w.take_caught_up([str(root / "while left out.jpg")])) == 1
