"""A folder's page on the People tab: who lives in the folder, and who only turns up in its files."""

from __future__ import annotations

from contextlib import closing

import numpy as np

from mediamind.core import people_hub
from mediamind.core.faces import teach
from mediamind.store.db import open_library_db
from mediamind.store.people_layout import PeopleLayoutStore

from test_arrivals import KESTREL, _face, _index, _near, _picture
from test_people_hub import _people, band  # noqa: F401  (fixture)


def test_a_folder_group_lists_who_lives_there_and_apart_who_is_only_seen_there(band):  # noqa: F811
    client, root = band
    with closing(open_library_db(root)) as conn:
        file_id = _index(conn, root, _picture(root / "orbit" / "Nettle" / "visit.png", 9))
        teach.add_examples(conn, [_face(conn, file_id, _near(np.roll(KESTREL, 7)))], name="Wren")
        conn.commit()
    people_hub.forget()

    orbit, = client.get("/v1/people-view/overview").json()["families"]
    people = _people(client)

    assert set(orbit["homes"]) == {people["Nettle"]["id"], people["Jasper"]["id"]}
    assert orbit["visitors"] == [{"id": people["Wren"]["id"], "files": 1}]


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
