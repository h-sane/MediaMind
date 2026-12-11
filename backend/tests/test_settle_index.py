"""Row 149: what the migration leaves to the user can be read and answered; ids and orphans."""

from __future__ import annotations

import json
from contextlib import closing
from pathlib import Path

import pytest

from mediamind.cli import main
from mediamind.config import app_data_dir, library_index_db_path
from mediamind.core.faces import corrections
from mediamind.core.libraries import LibraryRegistry
from mediamind.store import settle
from mediamind.store.db import open_library_db
from mediamind.store.migrate_index import PERSON_ID_BASE, migrate
from mediamind.store.migrate_shared import remap_layout
from mediamind.store.persons import merge_persons
from test_migrate_index import _built, _data, _done, _face, _folder, _person, _seed_folder_indexes  # noqa: F401


def _migrate() -> None:
    """Moved to one index, with the pictures it names really on disk."""
    migrate(LibraryRegistry(), apply=True)
    for root, path in _built("SELECT root, path FROM files JOIN volumes ON volumes.id = files.volume_id"):
        Path(root, path).parent.mkdir(parents=True, exist_ok=True)
        Path(root, path).write_bytes(b"x")


def _no(conn, person, content="h1") -> None:
    conn.execute("INSERT INTO rejected_matches (content_hash, provider_id, bbox_x1, bbox_y1, bbox_x2, bbox_y2, "
                 "person_id, created_at) VALUES (?, 'p', 0, 0, 100, 100, ?, 1)", (content, person))


def _index():
    return closing(settle.open_index())


def _names(conn, table="face_assignments") -> list:
    return [r[0] for r in conn.execute(f"SELECT p.name FROM {table} a JOIN persons p ON p.id = a.person_id "
                                       "ORDER BY p.name")]


def _two_names(tmp_path):
    _, a = _folder(tmp_path / "all")
    _, b = _folder(tmp_path / "all" / "inner")
    _face(a, "inner/x.jpg", _person(a, "Asha"))
    _face(b, "x.jpg", _person(b, "Bela", face=1))
    _done(a, b)
    _migrate()


@pytest.mark.parametrize("name", ["Bela", None])
def test_two_names_for_a_face_is_one_question(tmp_path, name):
    _two_names(tmp_path)
    with _index() as conn:
        [item] = settle.items(conn)
        assert item["kind"] == "two_names" and {p["name"] for p in item["persons"]} == {"Asha", "Bela"}
        assert item["files"] == ["x.jpg"] or item["files"][0].endswith("inner/x.jpg")
        picked = next((str(p["id"]) for p in item["persons"] if p["name"] == name), "none")
        settle.answer(conn, item["id"], picked)
        assert settle.items(conn) == []
        assert _names(conn) == ([name] if name else [])
        assert _names(conn, "rejected_matches") == ([] if name else ["Asha", "Bela"])
        face = conn.execute("SELECT p.name FROM faces f LEFT JOIN persons p ON p.id = f.person_id").fetchone()
        assert face[0] == name


def test_a_name_against_a_no_can_be_taken_either_way(tmp_path):
    _, a = _folder(tmp_path / "all")
    _, b = _folder(tmp_path / "all" / "inner")
    _face(a, "inner/x.jpg", _person(a, "Asha"))
    other = _person(b, "Asha")
    _face(b, "x.jpg", other, answer=None)
    _no(b, other)
    _done(a, b)
    _migrate()
    with _index() as conn:
        [item] = settle.items(conn)
        assert item["kind"] == "name_against_no"
        settle.answer(conn, item["id"], str(item["persons"][0]["id"]))
        assert _names(conn) == ["Asha"] and _names(conn, "rejected_matches") == []


@pytest.mark.parametrize("choice, people", [("same", 1), ("different", 2)])
def test_a_split_name(tmp_path, choice, people):
    _, a = _folder(tmp_path / "a")
    _, b = _folder(tmp_path / "b")
    _face(a, "x.jpg", _person(a, "Asha"))
    second = _person(b, "Asha", face=1)
    _face(b, "y.jpg", second, content="h2")
    _no(b, second, content="h3")
    _done(a, b)
    _migrate()
    with _index() as conn:
        [item] = settle.items(conn)
        assert item["kind"] == "split_name"
        settle.answer(conn, item["id"], choice)
        assert conn.execute("SELECT count(*) FROM persons").fetchone()[0] == people
        assert _names(conn, "rejected_matches") == ["Asha"]  # a merge keeps the No
        assert len(_names(conn)) == 2
        assert conn.execute("SELECT count(*) FROM dismissed_merge_suggestions").fetchone()[0] == people - 1


def test_a_wrong_answer_changes_nothing(tmp_path):
    _two_names(tmp_path)
    with _index() as conn:
        [item] = settle.items(conn)
        with pytest.raises(ValueError):
            settle.answer(conn, item["id"], "same")
        assert len(settle.items(conn)) == 1


def test_one_relative_home_in_two_folders_is_two_homes(tmp_path):
    for folder in ("a", "b"):
        _, conn = _folder(tmp_path / folder)
        person = _person(conn, "Asha")
        conn.execute("UPDATE persons SET primary_folder_path = 'People/Asha' WHERE id = ?", (person,))
        _face(conn, "x.jpg", person, content=folder)
        _done(conn)
    assert migrate(LibraryRegistry())["to settle: two_home_folders"] == 1


def test_new_person_numbers_never_meet_old_ones_and_the_layout_follows(tmp_path):
    library, a = _folder(tmp_path / "a")
    old = _person(a, "Asha")
    _face(a, "x.jpg", old)
    _done(a)
    _migrate()
    with _index() as conn:
        new = conn.execute("SELECT id FROM persons").fetchone()[0]
        assert new > PERSON_ID_BASE
        key, folder_key = f"p:{library.id}:{old}", "f:/somewhere"
        layout = {"pins": [key, folder_key], "hidden": ["p:gone:4"], "unusable": [],
                  "collections": [{"id": "c1", "name": "x", "members": [key]}]}
        out = remap_layout(layout, conn)
    assert out["pins"] == [f"p:{library.id}:{new}", folder_key]
    assert out["hidden"] == ["p:gone:4"]
    assert out["collections"][0]["members"] == [f"p:{library.id}:{new}"]


def test_an_index_with_no_folder_is_counted_and_kept(tmp_path):
    library, a = _folder(tmp_path / "a")
    _face(a, "x.jpg", _person(a, "Asha"))
    _done(a)
    gone, b = _folder(tmp_path / "b")
    _face(b, "y.jpg", _person(b, "Bela"), content="only-here")
    _done(b)
    left = library_index_db_path(gone.root)
    LibraryRegistry().remove(gone.id)
    report = migrate(LibraryRegistry(), apply=True)
    assert report["indexes with no folder (left on disk, not imported)"] == "1; 1 hold 1 answers found nowhere else"
    assert left.exists()


def test_export_says_what_the_index_holds_and_never_overwrites(tmp_path):
    _, a = _folder(tmp_path / "a")
    asha = _person(a, "Asha")
    _face(a, "x.jpg", asha)
    _no(a, asha, content="h2")
    a.execute("INSERT INTO manual_tags (path, person_id, tagged_at) VALUES ('z.jpg', ?, 1)", (asha,))
    _done(a)
    _migrate()
    out = tmp_path / "answers.json"
    assert main(["index", "export", str(out)]) == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    [name] = data["names"]
    assert (name["person"], name["content_hash"], name["files"][0].endswith("x.jpg")) == ("Asha", "h1", True)
    assert [n["person"] for n in data["not_this_person"]] == ["Asha"]
    assert data["tags"][0]["person"] == "Asha" and data["tags"][0]["path"].endswith("z.jpg")
    assert [p["name"] for p in data["people"]] == ["Asha"]
    assert main(["index", "export", str(out)]) == 1


def test_merging_two_people_keeps_the_no_and_the_tag(tmp_path):
    _, a = _folder(tmp_path / "a")
    source, target = _person(a, "Asha"), _person(a, "Bela", face=1)
    _no(a, source)
    a.execute("INSERT INTO manual_tags (path, person_id, tagged_at) VALUES ('z.jpg', ?, 1)", (source,))
    a.commit()
    assert merge_persons(a, source, target)
    assert [r[0] for r in a.execute("SELECT person_id FROM rejected_matches")] == [target]
    assert [r[0] for r in a.execute("SELECT person_id FROM manual_tags")] == [target]
    _done(a)


def test_an_empty_record_of_a_name_is_not_asked_about(tmp_path):
    _, a = _folder(tmp_path / "a")
    _, b = _folder(tmp_path / "b")
    _no(b, _person(b, "Asha", face=1))  # made to ask "is this Asha?", answered no
    _face(a, "x.jpg", _person(a, "Asha"))
    _done(a, b)
    _migrate()
    with _index() as conn:
        assert settle.items(conn) == []
        [person] = conn.execute("SELECT id FROM persons").fetchall()
        assert conn.execute("SELECT count(*) FROM faces WHERE person_id = ?", (person[0],)).fetchone()[0] == 1
        assert _names(conn, "rejected_matches") == ["Asha"]


def test_two_names_can_be_one_person(tmp_path):
    _, a = _folder(tmp_path / "all")
    _, b = _folder(tmp_path / "all" / "inner")
    first, second = _person(a, "Asha"), _person(b, "Bela", face=1)
    for content, name in (("h1", "x.jpg"), ("h2", "y.jpg")):  # the same two names, on two files
        _face(a, f"inner/{name}", first, content=content)
        _face(b, name, second, content=content)
    _done(a, b)
    _migrate()
    with _index() as conn:
        item = settle.items(conn)[0]
        kept = next(p["id"] for p in item["persons"] if p["name"] == "Bela")
        settle.answer(conn, item["id"], f"keep:{kept}")
        assert settle.items(conn) == []
        assert [r[0] for r in conn.execute("SELECT name FROM persons")] == ["Bela"]
        assert _names(conn) == ["Bela", "Bela"] and _names(conn, "rejected_matches") == []


def test_naming_finds_the_person_from_another_folder(tmp_path, monkeypatch):
    from mediamind.core.faces import teach
    from mediamind.store.db import open_library_db

    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    registry = LibraryRegistry()
    registry.add(a), registry.add(b)
    migrate(registry, apply=True)
    monkeypatch.setenv("MEDIAMIND_INDEX", "unified")
    ids = []
    for folder in (a, b):
        with closing(open_library_db(folder)) as conn:
            ids.append(teach._ensure_person(conn, "p", "Asha"))
            conn.commit()
            assert conn.execute("SELECT name FROM persons WHERE id = ?", (ids[-1],)).fetchone()
    assert ids[0] == ids[1]


def _split_ashas(tmp_path):
    """Two groups both called Asha, one picture each, in folders a and b."""
    _, a = _folder(tmp_path / "a")
    library, b = _folder(tmp_path / "b")
    _face(a, "x.jpg", _person(a, "Asha"))
    _face(b, "y.jpg", _person(b, "Asha", face=1), content="h2")
    _done(a, b)
    _migrate()
    with _index() as conn:
        assert [i["kind"] for i in settle.items(conn)] == ["split_name"]
    return library


def _ashas(conn) -> int:
    return conn.execute("SELECT count(*) FROM persons WHERE name = 'Asha'").fetchone()[0]


def test_naming_a_group_someone_else_closes_the_question(tmp_path, monkeypatch):
    library = _split_ashas(tmp_path)
    monkeypatch.setenv("MEDIAMIND_INDEX", "unified")
    with closing(open_library_db(library.root)) as conn:
        [face] = [r["id"] for r in conn.execute("SELECT faces.id FROM faces JOIN files ON files.id = faces.file_id")]
        corrections.name_faces(LibraryRegistry(), library.id, conn, [face], name="Bela")
        conn.commit()
    with _index() as conn:
        assert settle.items(conn) == [] and _ashas(conn) == 1


def test_deleting_a_groups_pictures_closes_the_question(tmp_path):
    _split_ashas(tmp_path)
    (tmp_path / "b" / "y.jpg").unlink()
    with _index() as conn:
        assert settle.items(conn) == [] and _ashas(conn) == 1
        assert conn.execute("SELECT count(*) FROM faces").fetchone()[0] == 1


def test_a_folder_out_of_reach_closes_nothing(tmp_path):
    _split_ashas(tmp_path)
    (tmp_path / "b").rename(tmp_path / "unplugged")
    with _index() as conn:
        assert [i["kind"] for i in settle.items(conn)] == ["split_name"] and _ashas(conn) == 2


def test_deleting_the_file_closes_the_question_about_its_face(tmp_path):
    _two_names(tmp_path)
    (tmp_path / "all" / "inner" / "x.jpg").unlink()
    with _index() as conn:
        assert settle.items(conn) == []


def test_naming_the_face_closes_the_question_about_it(tmp_path):
    _two_names(tmp_path)
    with _index() as conn:
        [item] = settle.items(conn)
        settle._name_face(conn, item["face"], item["persons"][0]["id"], [])
        conn.commit()
        assert settle.items(conn) == []


def test_answering_a_question_that_closed_itself_is_not_an_error(tmp_path):
    _split_ashas(tmp_path)
    with _index() as conn:
        [item] = settle.items(conn)
        (tmp_path / "b" / "y.jpg").unlink()
        settle.answer(conn, item["id"], "same")
        assert settle.items(conn) == []


def test_a_group_with_no_listed_folder_keeps_the_question(tmp_path):
    _split_ashas(tmp_path)
    with _index() as conn:
        conn.execute("DELETE FROM folders WHERE path LIKE '%/b'")
        conn.commit()
        assert [i["kind"] for i in settle.items(conn)] == ["split_name"] and _ashas(conn) == 2
