"""The switch to one index and back (row 150), on temporary data."""

from __future__ import annotations

import json
import os
from contextlib import closing

import pytest

from mediamind.cli import main
from mediamind.config import app_data_dir, library_index_db_path, people_layout_path
from mediamind.core.libraries import LibraryRegistry
from mediamind.store import switch, unified_views
from mediamind.store.db import moved_marker, open_library_db
from mediamind.store.global_people import open_global_db
from test_migrate_index import _data, _done, _face, _folder, _person, _seed_folder_indexes  # noqa: F401


@pytest.fixture(autouse=True)
def _new_enough_sqlite(monkeypatch):
    monkeypatch.setattr(switch, "sqlite_is_safe", lambda version=None: True)


def _library(tmp_path):
    library, conn = _folder(tmp_path / "a")
    person = _person(conn, "Asha")
    _face(conn, "x.jpg", person)
    _done(conn)
    people_layout_path().write_text(json.dumps({"pins": [f"p:{library.id}:{person}"]}), encoding="utf-8")
    return library, person


def _name_in(library) -> str:
    with closing(open_library_db(library.root)) as conn:
        return conn.execute("SELECT name FROM persons").fetchone()[0]


def test_switch_then_rollback(tmp_path):
    library, person = _library(tmp_path)
    old = library_index_db_path(library.root)
    layout = people_layout_path().read_bytes()

    report = switch.switch(LibraryRegistry())

    assert switch.state() | {"sqlite": 0} == {"switched": True, "sqlite": 0, "sqlite_ok": True, "to_settle": 0}
    assert not os.access(old, os.W_OK)
    backup = app_data_dir() / "backups"
    assert [p.name for p in backup.glob("switch-*")] == [os.path.basename(report["backup"])]
    assert (backup / os.path.basename(report["backup"]) / old.relative_to(app_data_dir())).exists()
    assert json.loads(people_layout_path().read_text())["pins"] != [f"p:{library.id}:{person}"]
    assert _name_in(library) == "Asha"  # through the door, from the one index
    with closing(open_library_db(library.root)) as conn:
        conn.execute("UPDATE main.persons SET name = 'Bela'")
        conn.commit()
    open_global_db().close()
    with pytest.raises(switch.SwitchError):
        switch.switch(LibraryRegistry())

    back = switch.rollback(LibraryRegistry())

    assert os.access(old, os.W_OK) and not moved_marker().exists()
    assert people_layout_path().read_bytes() == layout
    assert _name_in(library) == "Asha"
    assert (app_data_dir() / back["new_index_kept_as"]).exists()
    assert "Bela" in open(back["answers_since_the_switch"], encoding="utf-8").read()
    switch.switch(LibraryRegistry())  # and it can be done again
    assert _name_in(library) == "Asha"


def test_a_missing_index_is_never_replaced_by_an_empty_one(tmp_path):
    library, _ = _library(tmp_path)
    switch.switch(LibraryRegistry())
    (app_data_dir() / "index.sqlite3").unlink()
    with pytest.raises(unified_views.IndexMissing):
        open_library_db(library.root)
    with pytest.raises(unified_views.IndexMissing):
        open_global_db()
    assert not (app_data_dir() / "index.sqlite3").exists()


def test_a_folder_added_after_the_switch_opens(tmp_path):
    _library(tmp_path)
    switch.switch(LibraryRegistry())
    library, conn = _folder(tmp_path / "new")
    _done(conn)
    with closing(open_library_db(library.root)) as again:
        assert again.execute("SELECT count(*) FROM persons").fetchone()[0] == 0


def test_a_failure_part_way_leaves_the_folder_indexes_in_use(tmp_path, monkeypatch):
    library, _ = _library(tmp_path)
    layout = people_layout_path().read_bytes()
    monkeypatch.setattr(switch, "moved_marker", lambda: tmp_path / "x" / "MOVED")
    monkeypatch.setattr(type(tmp_path), "write_text", lambda *a, **k: (_ for _ in ()).throw(OSError("full")))
    with pytest.raises(OSError):
        switch.switch(LibraryRegistry())
    assert people_layout_path().read_bytes() == layout and not moved_marker().exists()
    assert os.access(library_index_db_path(library.root), os.W_OK)
    assert not (app_data_dir() / "index.sqlite3").exists()


def test_old_sqlite_is_refused(tmp_path, monkeypatch):
    monkeypatch.undo()
    assert not switch.sqlite_is_safe((3, 45, 1)) and not switch.sqlite_is_safe((3, 51, 2))
    assert switch.sqlite_is_safe((3, 51, 3)) and switch.sqlite_is_safe((3, 50, 7)) and switch.sqlite_is_safe((3, 44, 6))


def test_the_command_previews_until_told(tmp_path, capsys):
    _library(tmp_path)
    assert main(["index", "switch"]) == 0
    assert not moved_marker().exists() and "preview" in capsys.readouterr().out
    assert main(["index", "switch", "--yes"]) == 0 and moved_marker().exists()
    assert main(["index", "settle"]) == 0
    assert main(["index", "rollback"]) == 0 and not moved_marker().exists()
