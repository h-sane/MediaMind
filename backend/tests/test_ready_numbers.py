"""The numbers on Who's who are one count: each person's Ready list, the button and what Move takes.

2026-12-24: the page listed 221 files as ready while the button said 131. Ignoring a stranger the
sort had asked about ("Is this Ana?") recorded a No to Ana for the whole file, so the engine took
Ana's own faces out of it: answering Check removed the file from the count instead of adding it."""

import numpy as np
from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.api.routes import folder_inbox
from mediamind.core import placement, whos_who_cache
from mediamind.core.faces import teach
from mediamind.store import rejected_matches
from mediamind.store.db import open_library_db
from conftest import insert
from test_people_folders import P, _face, _file

ANA, BEN, CAT, STRANGER = [1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]


def _ask(conn, face, person):
    insert(conn, "INSERT INTO pending_matches (face_id, person_id, confidence) VALUES (?, ?, 0.4)", (face, person))


def _elsewhere(conn, inbox, name, *looks):
    """Pictures of someone with nobody named in them: a face seen in three is no passer-by (store/strangers.py)."""
    for i, look in enumerate(looks):
        _face(conn, _file(conn, inbox, f"{name}{i}.jpg"), 0, look)


def _setup(tmp_path, monkeypatch, client):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    inbox = tmp_path / "Inbox"
    inbox.mkdir()
    lib = client.post("/v1/libraries", json={"path": str(inbox)}).json()["id"]
    client.put(f"/v1/libraries/{lib}/role", json={"role": "inbox"})
    conn = open_library_db(inbox)
    f = {n: _file(conn, inbox, n + ".jpg") for n in ("alone", "asked", "other", "pair", "cat")}
    ids = {}
    ids["ana"] = teach.add_examples(conn, [_face(conn, f["alone"], 0, ANA)], name="Ana")
    ids["ben"] = teach.add_examples(conn, [_face(conn, f["pair"], 200, BEN)], name="Ben")
    teach.add_examples(conn, [_face(conn, f["cat"], 0, CAT)], name="Cat")
    # Named by the sort, not by the user.
    for n in ("asked", "other", "pair"):
        conn.execute("UPDATE main.faces SET person_id = ? WHERE id = ?", (ids["ana"], _face(conn, f[n], 0, ANA)))
    ids["stranger"] = _face(conn, f["asked"], 200, STRANGER)
    ids["nobody"] = _face(conn, f["other"], 200, STRANGER)
    _elsewhere(conn, inbox, "nobody", [0, 0, 0.6, 0.8], [0, 0, -0.6, 0.8])
    _ask(conn, ids["stranger"], ids["ana"])
    conn.commit()
    conn.close()
    for who in ("ana", "ben"):
        (tmp_path / who).mkdir()
        assert client.put(f"/v1/libraries/{lib}/teach/people/{ids[who]}/primary-location",
                          json={"path": str(tmp_path / who)}).status_code == 200
    placement.forget_named_files()
    return lib, inbox, f, ids


def _ready(client, lib):
    placement.forget_named_files()
    whos_who_cache.forget()  # as any answer through the engine does
    r = client.get(f"/v1/libraries/{lib}/inbox/ready").json()
    people = {p["name"]: p for p in r["people"]}
    registry = client.app.state.registry
    for p in people.values():
        lists = [p["files"], [h["path"] for h in p["check"]], [h["path"] for h in p["other"]], p["copies"],
                 *p["groups"].values()]
        assert sum(map(len, lists)) == len(set().union(*lists)) == p["files_here"], p  # each file in one list
        if p["folder"]:
            assert p["ready"] == len(p["files"])
            assert folder_inbox._plan(registry, registry.get(lib), p["name"])[2]["moves"] == p["ready"]
        else:
            assert p["ready"] == 0
    assert r["ready_total"] == sum(p["ready"] for p in people.values()) + len(r["groups_ready"])
    assert folder_inbox._plan(registry, registry.get(lib), None)[2]["moves"] == r["ready_total"]
    return r, people


def test_a_file_becomes_ready_when_its_other_face_is_answered(tmp_path, monkeypatch):
    with TestClient(create_app()) as client:
        lib, _, _, ids = _setup(tmp_path, monkeypatch, client)
        r, people = _ready(client, lib)
        # asked.jpg's other face is taken for Ana, who is in it: nothing to check.
        assert r["ready_total"] == 2 and sorted(people["Ana"]["files"]) == ["alone.jpg", "asked.jpg"]
        assert not people["Ana"]["check"]
        assert [h["path"] for h in people["Ana"]["other"]] == ["other.jpg"]
        assert people["Cat"]["files"] == ["cat.jpg"]

        assert client.post(f"/v1/libraries/{lib}/faces/{ids['nobody']}/reject").status_code == 200
        r, people = _ready(client, lib)
        assert r["ready_total"] == people["Ana"]["ready"] == 3
        assert sorted(people["Ana"]["files"]) == ["alone.jpg", "asked.jpg", "other.jpg"]


def test_group_pictures_with_a_folder_are_counted_once_and_apart(tmp_path, monkeypatch):
    with TestClient(create_app()) as client:
        lib, _, _, _ = _setup(tmp_path, monkeypatch, client)
        monkeypatch.setattr(placement, "group_rules", lambda gp: {
            placement.group_key({"ana", "ben"}): placement.GroupRule(str(tmp_path / "duo"))})
        r, people = _ready(client, lib)
        assert r["groups_ready"] == ["pair.jpg"] and r["ready_total"] == 3  # alone, asked and the pair
        assert people["Ben"]["ready"] == 0


def test_a_face_like_theirs_that_is_not_them_keeps_the_file_waiting(tmp_path, monkeypatch):
    with TestClient(create_app()) as client:
        lib, inbox, f, ids = _setup(tmp_path, monkeypatch, client)
        conn = open_library_db(inbox)
        fid = _file(conn, inbox, "double.jpg")
        conn.execute("UPDATE main.faces SET person_id = ? WHERE id = ?", (ids["ana"], _face(conn, fid, 0, ANA)))
        _face(conn, fid, 200, np.asarray([0.9, 0.1, 0, 0]))
        _elsewhere(conn, inbox, "twin", [0.8, 0, 0.6, 0], [0.8, 0, -0.6, 0])
        conn.commit()
        assert "double.jpg" in _ready(client, lib)[1]["Ana"]["files"]  # the same person twice
        rejected_matches.record(conn, "hdouble.jpg", P, (200, 0, 300, 100), ids["ana"], 0)
        conn.commit()
        conn.close()
        assert "double.jpg" in [h["path"] for h in _ready(client, lib)[1]["Ana"]["other"]]
