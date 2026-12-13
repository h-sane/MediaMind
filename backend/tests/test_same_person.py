"""Two names for one person: the People page asks, and a yes removes one name everywhere."""

import json
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.core import example_cache
from mediamind.core.faces import teach
from mediamind.store import global_people as gp_store
from mediamind.store.db import open_library_db

from conftest import insert
from test_arrivals import KESTREL, WILLOW, P, _face, _index, _near, _picture, _pm, _register


def _name(folder, picture: str, colour: int, vector, name: str) -> None:
    with closing(open_library_db(folder)) as conn:
        face = _face(conn, _index(conn, folder, _picture(folder / picture, colour)), _near(vector))
        teach.add_examples(conn, [face], name=name)
        if not conn.execute("SELECT 1 FROM scans").fetchone():  # the People page lists scanned folders
            insert(conn, "INSERT INTO scans (id, type, state, params, started_at, finished_at) VALUES (?, 'faces', 'succeeded', ?, 0, 1)",
                   (f"s-{folder.name}", json.dumps({"provider_id": P})))
        conn.commit()


@pytest.mark.parametrize("mode", ["folders", "unified"])
def test_two_names_for_one_face_are_asked_about_and_merged(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("MEDIAMIND_INDEX", mode)
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        home, phone = tmp_path / "Home", tmp_path / "Phone"
        _register(client, home)
        _register(client, phone)
        _name(home, "a.png", 1, KESTREL, "Nettle")
        _name(home, "b.png", 2, KESTREL, "Bay Nettle")   # same folder
        _name(phone, "c.png", 3, KESTREL, "Nettle")      # and another
        _name(phone, "d.png", 4, WILLOW, "Yarrow")       # someone else

        def people():
            example_cache.refresh(client.app.state.registry)  # what the app does after a naming
            entries = client.get("/v1/people-view/overview").json()["entries"]
            return {e["name"]: e for e in entries if e["name"]}

        before = people()
        asked = {(n, other["entry_id"]) for n, e in before.items() for other in e["duplicates"]}
        assert asked == {("Nettle", before["Bay Nettle"]["id"]), ("Bay Nettle", before["Nettle"]["id"])}

        res = client.post("/v1/people-view/same-person", json={"keep": "Bay Nettle", "drop": "Nettle"})
        assert res.status_code == 200, res.text

        after = people()
        assert set(after) == {"Bay Nettle", "Yarrow"}
        assert after["Bay Nettle"]["face_count"] == 3 and not after["Bay Nettle"]["duplicates"]
        for folder in (home, phone):
            with closing(open_library_db(folder)) as conn:
                assert "Nettle" not in [r["name"] for r in conn.execute("SELECT name FROM persons")]
        with closing(gp_store.open_global_db()) as gp:
            assert "Nettle" not in [p.name for p in gp_store.list_global_persons(gp)]
        lib_id = client.get("/v1/libraries").json()[0]["id"]
        offered = client.get(f"/v1/libraries/{lib_id}/teach/names").json()
        assert "'Nettle'" not in str(offered) and "Bay Nettle" in str(offered)


def test_two_people_kept_apart_are_not_asked_about_again(tmp_path):
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        home = tmp_path / "Home"
        _register(client, home)
        _name(home, "a.png", 1, KESTREL, "Sorrel")
        _name(home, "b.png", 2, KESTREL, "Teasel")

        def asked():
            example_cache.refresh(client.app.state.registry)
            return [d for e in client.get("/v1/people-view/overview").json()["entries"] for d in e["duplicates"]]

        assert len(asked()) == 2
        assert client.post("/v1/people-view/not-same-person", json={"keep": "Teasel", "drop": "Sorrel"}).status_code == 200
        assert asked() == []
