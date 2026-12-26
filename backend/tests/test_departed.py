"""A file the app removed or moved is off the page at once, whatever an older listing says (2026-12-25)."""

from __future__ import annotations

import shutil
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from mediamind.core import copies, copy_sets, departed, fsops, safety
from test_arrival_summary import _index, _picture, _register
from test_copies_elsewhere import _check, _page, client, two  # noqa: F401  (fixtures)


@pytest.fixture
def slow_vault(monkeypatch):
    """Folders keep the listing they were first given, as a vault that does not move their date."""
    real, kept = copies.names_in, {}

    def names_in(folder):
        if folder not in kept:
            kept[folder] = real(folder)
        return kept[folder]

    monkeypatch.setattr(copies, "names_in", names_in)
    monkeypatch.setattr(copies, "forget_listings", lambda paths: None)
    return kept


def _state(root: Path, path: Path, patient=False) -> str:
    return copies.Presence([SimpleNamespace(root=root)], patient=patient).state(str(path))


def _as_another_process() -> None:
    departed._left.clear()
    departed._file, departed._checked = None, 0.0


def test_a_removed_file_is_gone_for_every_process(tmp_path, monkeypatch, slow_vault):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    root = tmp_path / "KESTREL"
    a, b = _picture(root / "a.png", 1), _picture(root / "b.png", 2)
    assert _state(root, a) == _state(root, b) == "ok"
    safety.trash([a], permanent=True)
    assert [_state(root, a), _state(root, a, patient=True), _state(root, b)] == ["gone", "gone", "ok"]
    _as_another_process()
    assert [_state(root, a), _state(root, b)] == ["gone", "ok"]


def test_a_dry_run_leaves_everything_listed(tmp_path, monkeypatch, slow_vault):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    a = _picture(tmp_path / "KESTREL" / "a.png", 1)
    safety.trash([a], dry_run=True)
    assert _state(a.parent, a) == "ok"


def test_a_file_moved_away_and_back_shows_again(tmp_path, monkeypatch, slow_vault):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    a = _picture(tmp_path / "KESTREL" / "a.png", 1)
    (tmp_path / "WILLOW").mkdir()
    assert _state(a.parent, a) == "ok"
    there = fsops.move_one(a, tmp_path / "WILLOW")
    assert _state(a.parent, a) == "gone"
    fsops.move_one(there, a.parent)
    assert _state(a.parent, a) == "ok"


def test_a_file_put_back_in_explorer_shows_once_its_folder_is_listed_again(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    a = _picture(tmp_path / "KESTREL" / "a.png", 1)
    aside = shutil.copy(a, tmp_path / "aside.png")
    safety.trash([a], permanent=True)
    assert _state(a.parent, a) == "gone"
    time.sleep(0.1)
    shutil.copy(aside, a)
    assert _state(a.parent, a, patient=True) == "ok"


def test_a_removed_copy_is_not_paired_again(client, two, slow_vault):
    far, inbox, _, inbox_id = two
    _check(client, inbox_id)
    assert _page(client, inbox_id)["groups"]
    safety.trash([far / "old.png"], permanent=True)
    assert _page(client, inbox_id)["groups"] == []
    shutil.copy(inbox / "new.png", inbox / "newer.png")
    assert _check(client, inbox_id)["elsewhere"] == 0


def test_a_copy_deleted_in_explorer_is_not_paired_from_an_old_listing(client, two, slow_vault):
    far, _, _, inbox_id = two
    copies.names_in(str(far))
    (far / "old.png").unlink()
    assert _check(client, inbox_id)["elsewhere"] == 0
    assert _page(client, inbox_id)["groups"] == []


def test_no_drive_is_asked_while_the_index_is_held_for_writing(client, two, monkeypatch):
    far, inbox, _, inbox_id = two
    shutil.copy(_picture(far / "second.png", 3), inbox / "second again.png")
    _index(far, far / "second.png")
    held, connections, real, opened = [], [], copies.Presence.missing, copies.gp_store.open_global_db

    def open_global_db(*args, **kw):
        conn = opened(*args, **kw)
        connections.append((threading.get_ident(), conn))
        return conn

    def missing(self, path):
        for thread, c in connections:
            if thread != threading.get_ident():
                continue  # background work writing while this thread asks a drive holds nothing up
            try:
                held.append(c.in_transaction)
            except Exception:  # closed
                pass
        return real(self, path)

    monkeypatch.setattr(copies.gp_store, "open_global_db", open_global_db)
    monkeypatch.setattr(copies.Presence, "missing", missing)
    assert _check(client, inbox_id)["elsewhere"] == 2
    assert held and not any(held)


def test_a_set_that_lost_a_file_stays_closed_after_a_restart(client, two, monkeypatch):
    far, inbox, _, inbox_id = two
    _check(client, inbox_id)
    (far / "old.png").unlink()
    registry = client.app.state.registry
    with monkeypatch.context() as busy:
        busy.setattr(copies.Presence, "_still_up", lambda self, root: None)  # too busy to say: nothing is closed
        assert copies.close_dead(registry, str(inbox)) == 0
    assert copies.close_dead(registry, str(inbox)) == 0  # asked a moment ago
    copies._asked_dead.clear()
    assert copies.close_dead(registry, str(inbox)) == 1
    _as_another_process()
    monkeypatch.setattr(copies, "_listing", lambda *a: copies.UNKNOWN)  # just started: no folder listed yet
    assert _page(client, inbox_id)["groups"] == []


def test_nothing_goes_when_the_copy_to_keep_is_missing_and_the_page_learns_it(client, two, slow_vault):
    far, inbox, _, inbox_id = two
    _check(client, inbox_id)
    (group,) = _page(client, inbox_id)["groups"]
    size = (far / "old.png").stat().st_size
    (far / "old.png").unlink()  # outside the app
    assert _page(client, inbox_id)["groups"]
    with pytest.raises(copy_sets.Refused, match="the copy you keep"):
        copy_sets.remove(inbox, [copy_sets.Target(str(far / "old.png"), size)], [copy_sets.Target(str(inbox / "new.png"), size)])
    assert (inbox / "new.png").exists()
    assert _page(client, inbox_id)["groups"] == []
