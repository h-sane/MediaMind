"""A name goes when its last face has gone, and not a moment earlier."""

import sqlite3

from mediamind.store import ghost_names


def _index():
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
        CREATE TABLE persons (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE global_persons (id INTEGER PRIMARY KEY, name TEXT, primary_location TEXT);
        CREATE TABLE files (id INTEGER PRIMARY KEY, content_hash TEXT);
        CREATE TABLE faces (id INTEGER PRIMARY KEY, person_id INTEGER);
        CREATE TABLE manual_tags (person_id INTEGER);
        CREATE TABLE person_folders (person_id INTEGER, primary_folder_path TEXT);
        CREATE TABLE face_assignments (content_hash TEXT, source TEXT,
            person_id INTEGER REFERENCES persons(id) ON DELETE CASCADE);
        INSERT INTO persons VALUES (1, 'Kestrel'), (2, 'Willow'), (3, 'Yucca'), (4, 'Zinnia'),
            (5, 'Aster'), (6, 'Briar'), (7, NULL), (8, 'kestrel');
        INSERT INTO faces (person_id) VALUES (8);
        INSERT INTO global_persons VALUES (1, 'Willow', NULL), (2, 'Yucca', 'C:/YUCCA'), (3, 'Clover', NULL);
        INSERT INTO manual_tags VALUES (4);
        INSERT INTO files VALUES (1, 'still-here');
        INSERT INTO face_assignments VALUES ('still-here', 'cluster', 5), ('deleted', 'user', 6);
    """)
    return conn


def test_only_names_nothing_can_bring_back_are_found():
    # Kestrel has a face under another spelling, Yucca a folder, Zinnia a tagged file,
    # Aster's file is still indexed (a rescan), Briar was answered by the user.
    assert [g.name for g in ghost_names.find(_index())] == ["Clover", "Willow"]


def test_asked_for_by_hand_it_takes_answered_names_too():
    assert [g.name for g in ghost_names.find(_index(), keep_answered=False)] == ["Aster", "Briar", "Clover", "Willow"]


def test_removing_takes_the_name_everywhere_and_its_answers():
    conn = _index()
    conn.commit()
    ghost_names.remove(conn, keep_answered=False)
    assert {r[0] for r in conn.execute("SELECT name FROM persons")} == {"Kestrel", "kestrel", "Yucca", "Zinnia", None}
    assert [r[0] for r in conn.execute("SELECT name FROM global_persons")] == ["Yucca"]
    assert conn.execute("SELECT count(*) FROM face_assignments").fetchone()[0] == 0
    assert ghost_names.find(conn, keep_answered=False) == []
