"""The combined index, built from synthetic folder indexes (docs/ONE_INDEX_BLUEPRINT.md)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import numpy as np
import pytest

from mediamind.cli import main
from mediamind.config import app_data_dir, library_index_db_path
from mediamind.core.libraries import LibraryRegistry
from mediamind.store.global_people import open_global_db
from mediamind.store.db import open_library_db
from mediamind.store.migrate_index import MigrationError, migrate

ARCTIC = np.eye(4, dtype=np.float32)  # faces that are nothing like each other


@pytest.fixture(autouse=True)
def _seed_folder_indexes(monkeypatch):
    """These tests fill folder indexes and migrate them, whatever the run's own mode."""
    monkeypatch.delenv("MEDIAMIND_INDEX", raising=False)


@pytest.fixture(autouse=True)
def _data(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))


def _folder(path: Path) -> tuple:
    path.mkdir(parents=True, exist_ok=True)
    library = LibraryRegistry().add(path)
    return library, open_library_db(library.root)


def _person(conn, name, face=0) -> int:
    return conn.execute("INSERT INTO persons (auto_label, name, provider_id, centroid) VALUES ('P', ?, 'p', ?)",
                        (name, ARCTIC[face].tobytes())).lastrowid


def _face(conn, path, person, box=(0, 0, 100, 100), content="h1", answer: str | None = "user") -> None:
    row = conn.execute("SELECT id FROM files WHERE path = ?", (path,)).fetchone()
    file_id = row["id"] if row else conn.execute(
        "INSERT INTO files (path, kind, size, mtime, content_hash) VALUES (?, 'image', 1, 1, ?)",
        (path, content)).lastrowid
    conn.execute("INSERT INTO faces (file_id, provider_id, bbox_x1, bbox_y1, bbox_x2, bbox_y2, embedding, person_id) "
                 "VALUES (?, 'p', ?, ?, ?, ?, ?, ?)", (file_id, *box, ARCTIC[0].tobytes(), person))
    if answer:
        conn.execute("INSERT INTO face_assignments (content_hash, provider_id, bbox_x1, bbox_y1, bbox_x2, bbox_y2, "
                     "person_id, source, created_at) VALUES (?, 'p', ?, ?, ?, ?, ?, ?, 1)",
                     (content, *box, person, answer))


def _done(*conns) -> None:
    for conn in conns:
        conn.commit()
        conn.close()


def _built(sql: str) -> list:
    with closing(sqlite3.connect(app_data_dir() / "index.sqlite3")) as conn:
        return conn.execute(sql).fetchall()


def test_nested_folders_hold_one_file_and_one_person(tmp_path):
    parent, a = _folder(tmp_path / "all")
    child, b = _folder(tmp_path / "all" / "inner")
    _face(a, "inner/x.jpg", _person(a, "Asha"))
    _face(b, "x.jpg", _person(b, "asha"), box=(2, 1, 101, 99))  # a second scan, never the same box
    _done(a, b)
    before = {lib.id: library_index_db_path(lib.root).read_bytes() for lib in (parent, child)}

    report = migrate(LibraryRegistry(), apply=True)

    assert report["files"] == "2 rows -> 1 files" and report["faces"] == "2 rows -> 1 faces"
    assert report["people"] == "2 rows -> 1 people"
    assert report["names"] == "2 read: 1 kept, 1 said twice, 0 to settle"
    assert _built("SELECT count(*) FROM person_folders") == [(2,)]
    assert before == {lib.id: library_index_db_path(lib.root).read_bytes() for lib in (parent, child)}


def test_one_name_with_different_faces_stays_two_people(tmp_path):
    _, a = _folder(tmp_path / "a")
    _, b = _folder(tmp_path / "b")
    _person(a, "Asha", face=0)
    _person(b, "Asha", face=1)
    _done(a, b)
    report = migrate(LibraryRegistry())
    assert report["people"] == "2 rows -> 2 people" and report["to settle: split_name"] == 1
    assert not (app_data_dir() / "index.sqlite3").exists()  # dry run


def test_not_the_same_is_not_got_round_through_a_third(tmp_path):
    _, a = _folder(tmp_path / "a")
    _, b = _folder(tmp_path / "b")
    first, second = _person(a, "Asha"), _person(a, "Asha")
    a.execute("INSERT INTO dismissed_merge_suggestions (person_a_id, person_b_id, created_at) VALUES (?, ?, 1)",
              (first, second))
    _person(b, "Asha")
    _done(a, b)
    report = migrate(LibraryRegistry(), apply=True)
    assert report["people"] == "3 rows -> 2 people" and report["to settle: kept_apart"] >= 1


def test_two_user_names_for_one_face_are_left_for_the_user(tmp_path):
    _, a = _folder(tmp_path / "all")
    _, b = _folder(tmp_path / "all" / "inner")
    _face(a, "inner/x.jpg", _person(a, "Asha"))
    _face(b, "x.jpg", _person(b, "Bela", face=1))
    _done(a, b)
    report = migrate(LibraryRegistry(), apply=True)
    assert report["names"] == "2 read: 0 kept, 0 said twice, 2 to settle"
    assert _built("SELECT person_id FROM faces") == [(None,)]


def test_a_user_name_beats_a_guess_and_a_no_elsewhere_is_listed(tmp_path):
    _, a = _folder(tmp_path / "all")
    _, b = _folder(tmp_path / "all" / "inner")
    _face(a, "inner/x.jpg", _person(a, "Asha"))
    _face(b, "x.jpg", _person(b, "Bela", face=1), answer="cluster")
    asha = _person(a, "Chitra", face=2)
    _face(a, "y.jpg", asha, content="h2")
    other = _person(b, "Chitra", face=2)
    b.execute("INSERT INTO rejected_matches (content_hash, provider_id, bbox_x1, bbox_y1, bbox_x2, bbox_y2, person_id, "
              "created_at) VALUES ('h2', 'p', 0, 0, 100, 100, ?, 1)", (other,))
    _done(a, b)
    report = migrate(LibraryRegistry(), apply=True)
    assert _built("SELECT p.name FROM face_assignments a JOIN persons p ON p.id = a.person_id") == [("Asha",)]
    assert report["to settle: name_against_no"] == 2


def test_a_folder_whose_drive_is_away_is_still_carried(tmp_path, monkeypatch):
    _, a = _folder(tmp_path / "a")
    _face(a, "x.jpg", _person(a, "Asha"))
    _done(a)
    monkeypatch.setattr("mediamind.core.volumes._serial", lambda anchor: None)
    report = migrate(LibraryRegistry())
    assert report["volumes_away"] == 1 and report["files"] == "1 rows -> 1 files"


def test_an_unreadable_index_stops_everything(tmp_path):
    library, a = _folder(tmp_path / "a")
    _done(a)
    library_index_db_path(library.root).write_bytes(b"not a database" * 100)
    with pytest.raises(MigrationError):
        migrate(LibraryRegistry(), apply=True)
    assert not (app_data_dir() / "index.sqlite3").exists()


def test_the_command_prints_counts_and_no_names(tmp_path, capsys):
    _, a = _folder(tmp_path / "a")
    _face(a, "x.jpg", _person(a, "Asha"))
    _done(a)
    assert main(["index", "migrate"]) == 0
    out = capsys.readouterr().out
    assert "dry run" in out and "Asha" not in out


def test_a_name_in_the_outer_folder_survives_an_unnamed_inner_copy(tmp_path):
    _, a = _folder(tmp_path / "all")
    _, b = _folder(tmp_path / "all" / "inner")
    _face(a, "inner/x.jpg", _person(a, "Asha"), answer=None)
    _face(b, "x.jpg", _person(b, None), box=(1, 1, 99, 99), answer=None)
    _done(a, b)
    report = migrate(LibraryRegistry(), apply=True)
    assert report["people"] == "2 rows -> 1 people"
    assert _built("SELECT p.name FROM faces f JOIN persons p ON p.id = f.person_id") == [("Asha",)]


def test_an_unnamed_copy_does_not_join_two_names(tmp_path):
    _, a = _folder(tmp_path / "all")
    _, b = _folder(tmp_path / "all" / "mid")
    _, c = _folder(tmp_path / "all" / "mid" / "inner")
    _face(a, "mid/inner/x.jpg", _person(a, "Asha"), answer=None)
    _face(b, "inner/x.jpg", _person(b, "Bela", face=1), answer=None)
    _face(c, "x.jpg", _person(c, None), answer=None)
    _done(a, b, c)
    report = migrate(LibraryRegistry(), apply=True)
    assert report["people"] == "3 rows -> 2 people" and report["to settle: face_named_two_ways"] >= 1


def test_the_shared_store_comes_along_with_its_ids_translated(tmp_path):
    lib, a = _folder(tmp_path / "a")
    _face(a, "x.jpg", _person(a, "Other", face=1), content="h2")
    asha = _person(a, "Asha")
    _face(a, "y.jpg", asha)
    face_id = a.execute("SELECT id FROM faces WHERE person_id = ?", (asha,)).fetchone()["id"]
    _done(a)
    with closing(open_global_db()) as gp:
        gp.execute("INSERT INTO global_persons (id, name, created_at) VALUES (7, 'Asha', 1)")
        for local in (asha, 999):  # one person still there, one long gone
            gp.execute("INSERT INTO global_person_links VALUES (7, ?, ?, 'p')", (lib.id, local))
        gp.execute("INSERT INTO group_rules VALUES ('asha|bela', 'Asha, Bela', NULL, 1)")
        gp.execute("INSERT INTO global_move_actions (rowid, id, global_person_id, dest_folder, file_count, dry_run, "
                   "started_at) VALUES (41, 'm', 7, 'd', 1, 0, 1)")
        gp.execute("INSERT INTO inbox_dismissed VALUES (41)")
        gp.execute("INSERT INTO unknown_faces VALUES (?, ?, 'p', 'h1', ?, NULL, 1)", (lib.id, face_id, b"x"))
        gp.commit()

    report = migrate(LibraryRegistry(), apply=True)

    assert report["records about something gone"] == 1  # the link to the person long gone
    assert _built("SELECT p.name FROM global_person_links l JOIN persons p ON p.id = l.local_person_id") == [("Asha",)]
    assert _built("SELECT p.name FROM unknown_faces u JOIN faces f ON f.id = u.face_id "
                  "JOIN persons p ON p.id = f.person_id") == [("Asha",)]
    assert _built("SELECT m.rowid FROM global_move_actions m JOIN inbox_dismissed d ON d.move_id = m.rowid") == [(41,)]
    assert _built("SELECT key FROM group_rules") == [("asha|bela",)]
