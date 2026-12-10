"""Writes in one folder of the app-wide index leave every other folder as it was."""

from __future__ import annotations

import pytest

from mediamind.core.libraries import LibraryRegistry
from mediamind.store import face_writes, persons, unprocessed
from mediamind.store.db import open_library_db


@pytest.fixture
def folders(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_INDEX", "unified")
    roots = tmp_path / "here", tmp_path / "there"
    for root in roots:
        root.mkdir()
        LibraryRegistry().add(root)
    here, there = (open_library_db(r) for r in roots)
    yield here, there
    here.close()
    there.close()


def _put(conn, rel, person=None) -> tuple[int, int]:
    file_id = persons.upsert_file(conn, rel, "image", 1, 1.0, f"hash of {rel}", True)
    face_id = face_writes.add_face(conn, file_id, "fake", 0, (0, 0, 9, 9), bytes(32), person, 1.0)
    conn.commit()
    return file_id, face_id


def _paths(conn) -> list[str]:
    return sorted(r["path"] for r in conn.execute("SELECT path FROM files"))


def test_pruning_and_forgetting_stay_in_their_folder(folders):
    here, there = folders
    for conn in folders:
        _put(conn, "a.jpg")
        unprocessed.replace_unprocessed(conn, [("bad.jpg", "image", 1, "read_error", "No.")], "scan")
    face_writes.prune_unseen(here, "fake", set())
    unprocessed.replace_unprocessed(here, [], "scan2")
    here.commit()
    assert _paths(here) == [] and _paths(there) == ["a.jpg"]
    assert there.execute("SELECT count(*) FROM faces").fetchone()[0] == 1
    assert [u.path for u in unprocessed.list_unprocessed(there)] == ["bad.jpg"]


def test_a_shared_person_leaves_one_folder_only(folders):
    here, there = folders
    person = face_writes.add_person(there, "Person_001", "Asha", "fake")
    _put(there, "a.jpg", person)
    there.commit()
    face_writes.set_person_membership(here, person, "member")  # not in this folder: nothing happens
    assert here.execute("SELECT count(*) FROM persons").fetchone()[0] == 0
    _put(here, "b.jpg", person)
    persons.set_primary_folder(here, person, "People/Asha")
    assert there.execute("SELECT primary_folder_path FROM persons").fetchone()[0] is None

    face_writes.prune_unseen(here, "fake", set())
    face_writes.delete_person(here, person)
    here.commit()
    assert here.execute("SELECT count(*) FROM persons").fetchone()[0] == 0
    assert [r["name"] for r in there.execute("SELECT name FROM persons")] == ["Asha"]


def test_renaming_a_file_stays_inside_the_folder(folders):
    here, there = folders
    for conn in folders:
        _put(conn, "a.jpg")
    assert face_writes.move_file_path(here, "a.jpg", "sub/b.jpg") == 1
    here.commit()
    assert _paths(here) == ["sub/b.jpg"] and _paths(there) == ["a.jpg"]
    assert face_writes.forget_file(here, "a.jpg") == 0 and _paths(there) == ["a.jpg"]


def test_a_folder_removed_and_added_again_keeps_its_records(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_INDEX", "unified")
    root = tmp_path / "Pics"
    root.mkdir()
    conn = open_library_db(root)  # not registered yet
    unprocessed.replace_unprocessed(conn, [("bad.jpg", "image", 1, "read_error", "No.")], "scan")
    conn.close()
    registry = LibraryRegistry()
    for _ in range(2):
        added = registry.add(root)
        conn = open_library_db(root)
        assert [u.path for u in unprocessed.list_unprocessed(conn)] == ["bad.jpg"]
        conn.close()
        registry.remove(added.id)
