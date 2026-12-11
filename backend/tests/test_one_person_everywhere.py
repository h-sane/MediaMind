"""One person is one record app-wide: confirming a face in any folder, renaming and moving a file
never make a second one. Only the file belongs to a folder."""

from __future__ import annotations

import os
from contextlib import closing

import pytest

from mediamind.core.faces import teach
from mediamind.core.libraries import LibraryRegistry
from mediamind.core.reindex import reindex_moved
from mediamind.store.db import open_library_db
from mediamind.store.migrate_index import migrate
from mediamind.store.persons import rename_person
from test_migrate_index import _built, _data, _done, _face, _folder, _person  # noqa: F401


@pytest.fixture
def two_folders(tmp_path, monkeypatch):
    mine, source = tmp_path / "my data", tmp_path / "source"
    monkeypatch.setenv("MEDIAMIND_INDEX", "folders")  # seeded the old way, then moved to one index
    (_, a), (_, b) = _folder(mine), _folder(source)
    for conn, root, name, person, content in ((a, mine, "home.jpg", "Asha", "h1"), (b, source, "new.jpg", None, "h2")):
        (root / name).write_bytes(b"x")
        _face(conn, name, _person(conn, person), content=content, answer="user" if person else None)
        stat = (root / name).stat()
        conn.execute("UPDATE files SET size = ?, mtime = ?", (stat.st_size, stat.st_mtime))
    _done(a, b)
    migrate(LibraryRegistry(), apply=True)
    monkeypatch.setenv("MEDIAMIND_INDEX", "unified")
    return mine, source


def _count(table, where="1") -> int:
    return _built(f"SELECT count(*) FROM {table} WHERE {where}")[0][0]


def _asha() -> int:
    return _built("SELECT id FROM persons WHERE name = 'Asha'")[0][0]


def test_confirming_in_a_source_folder_uses_the_one_record(two_folders):
    _, source = two_folders
    asha = _asha()
    with closing(open_library_db(source)) as conn:
        [face] = conn.execute("SELECT id FROM faces").fetchone()
        assert teach.add_examples(conn, [face], name="asha") == asha
    assert _count("persons", "name IS NOT NULL") == 1 and _count("faces", f"person_id = {asha}") == 2


def test_moving_the_file_moves_only_the_file(two_folders):
    mine, source = two_folders
    with closing(open_library_db(source)) as conn:
        [face] = conn.execute("SELECT id FROM faces").fetchone()
        teach.add_examples(conn, [face], name="Asha")
    people, faces = _count("persons", "name IS NOT NULL"), _count("faces")
    os.replace(source / "new.jpg", mine / "new.jpg")
    reindex_moved(LibraryRegistry(), [(str(source / "new.jpg"), str(mine / "new.jpg"))])
    assert (_count("persons", "name IS NOT NULL"), _count("faces")) == (people, faces)
    assert _count("faces", f"person_id = {_asha()}") == 2
    with closing(open_library_db(source)) as conn:
        assert conn.execute("SELECT count(*) FROM files").fetchone()[0] == 0


def test_typing_an_existing_name_joins_that_person(two_folders):
    _, source = two_folders
    asha = _asha()
    with closing(open_library_db(source)) as conn:
        [other] = conn.execute("SELECT id FROM persons").fetchone()
        assert rename_person(conn, other, "asha")
    assert _count("persons", "name IS NOT NULL") == 1 and _count("faces", f"person_id = {other}") == 2
    assert _count("persons", f"id = {asha}") == 0
