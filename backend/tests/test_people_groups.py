"""A folder's page on the People tab: who lives in the folder, and who only turns up in its files."""

from __future__ import annotations

from contextlib import closing

import numpy as np

from mediamind.core import folder_choices, people_hub
from mediamind.core.faces import teach
from mediamind.store.db import open_library_db
from mediamind.store.people_layout import PeopleLayoutStore

from conftest import insert
from test_arrivals import KESTREL, P, WILLOW, _face, _index, _near, _picture
from test_people_hub import _people, band  # noqa: F401  (fixture)


def test_a_folder_group_lists_who_lives_there_and_apart_who_is_only_seen_there(band):  # noqa: F811
    client, root = band
    with closing(open_library_db(root)) as conn:
        file_id = _index(conn, root, _picture(root / "orbit" / "Nettle" / "visit.png", 9))
        teach.add_examples(conn, [_face(conn, file_id, _near(np.roll(KESTREL, 7)))], name="Wren")
        # Two folders nobody is set to live in: one with a face still to name, one kept for copies only.
        stranger = insert(conn, "INSERT INTO persons (auto_label, provider_id) VALUES ('Person 99', ?)", (P,)).lastrowid
        insert(conn, "INSERT INTO faces (file_id, provider_id, frame_no, bbox_x1, bbox_y1, bbox_x2, bbox_y2, embedding, person_id)"
                     " VALUES (?, ?, 0, 0, 0, 100, 100, ?, ?)",
               (_index(conn, root, _picture(root / "orbit" / "rehearsal" / "a.png", 11)), P,
                _near(np.roll(KESTREL, 13)).tobytes(), stranger))
        _index(conn, root, _picture(root / "orbit" / "posters" / "b.png", 12))
        conn.commit()
    folder_choices.change(duplicates_only=[root / "orbit" / "posters"])
    people_hub.forget()

    orbit, = client.get("/v1/people-view/overview").json()["families"]
    people = _people(client)

    assert set(orbit["homes"]) == {people["Nettle"]["id"], people["Jasper"]["id"]}
    assert orbit["visitors"] == [{"id": people["Wren"]["id"], "files": 1}]
    assert [(f["name"], f["files"], f["named"], f["unnamed"], f["duplicates_only"]) for f in orbit["loose"]] == [
        ("posters", 1, 0, 0, True), ("rehearsal", 1, 0, 1, False)]


def test_what_one_process_writes_about_people_the_others_see(tmp_path):
    """The engine writes pins and collections; another process answers the People page."""
    path = tmp_path / "people_layout.json"
    screen, engine = PeopleLayoutStore(path), PeopleLayoutStore(path)

    engine.pin("p:one:1")
    crew = engine.create_collection("Road crew")
    assert screen.pins() == ["p:one:1"]
    assert [c["id"] for c in screen.collections()] == [crew["id"]]

    engine.pin("p:one:2")
    screen.pin("p:one:3")  # a write starts from what is on disk, not from what was read at start
    assert engine.pins() == ["p:one:1", "p:one:2", "p:one:3"]


def test_someone_seen_in_one_file_says_so_until_their_face_turns_up_in_another(band):  # noqa: F811
    client, root = band
    base = _near(np.roll(KESTREL, 21)).astype(np.float32)
    base /= np.linalg.norm(base)
    other = _near(np.roll(WILLOW, 29)).astype(np.float32)
    other -= base * float(base @ other)
    similar = (0.7 * base + 0.714 * other / np.linalg.norm(other)).astype(np.float32)  # same person, far under auto-attach

    def face(conn, file_id, vector, person, frame=0):
        insert(conn, "INSERT INTO faces (file_id, provider_id, frame_no, bbox_x1, bbox_y1, bbox_x2, bbox_y2, embedding, person_id)"
                     " VALUES (?, ?, ?, 0, 0, 100, 100, ?, ?)", (file_id, P, frame, vector.tobytes(), person))

    def again():
        people_hub.forget()
        entries = client.get("/v1/people-view/overview").json()["entries"]
        return next(e["again"] for e in entries if e["auto_label"] == "Person 99")

    with closing(open_library_db(root)) as conn:
        person = insert(conn, "INSERT INTO persons (auto_label, provider_id) VALUES ('Person 99', ?)", (P,)).lastrowid
        first = _index(conn, root, _picture(root / "once.png", 31))
        face(conn, first, base, person)
        face(conn, first, base, person, frame=1)  # the same file again, as in a video
        conn.commit()
        assert again() == 0

        face(conn, _index(conn, root, _picture(root / "later.png", 32)), similar, None)
        conn.commit()
    assert again() == 1
