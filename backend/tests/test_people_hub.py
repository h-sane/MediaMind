"""The People page (docs/PEOPLE_TAB_V3_DESIGN.md): everyone with all their files, their own folder
and elsewhere, several people together, tags, the Folders view and the zip export."""

from __future__ import annotations

import json
import zipfile
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.core import people_hub, placement
from mediamind.core.faces import teach
from mediamind.store import global_people as gp_store
from mediamind.store.db import open_library_db

from conftest import insert
from test_arrivals import KESTREL, WILLOW, P, _face, _index, _job, _near, _picture, _pm, _register


@pytest.fixture
def band(tmp_path, monkeypatch):
    """bands/orbit/Nettle and bands/orbit/Jasper are their own folders; a party picture with both
    lies in bands/events/party, and one picture with nobody lies loose in bands."""
    monkeypatch.setenv("MEDIAMIND_INDEX", "unified")
    monkeypatch.setattr(people_hub, "REBUILD_AFTER_S", 0.0)
    root = tmp_path / "bands"
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        lib_id = _register(client, root)
        with closing(open_library_db(root)) as conn:
            def named(rel, seed, people):
                file_id = _index(conn, root, _picture(root / rel, seed))
                for i, (vector, name) in enumerate(people):
                    teach.add_examples(conn, [_face(conn, file_id, _near(vector), x=i * 120)], name=name)

            named("orbit/Nettle/a.png", 1, [(KESTREL, "Nettle")])
            named("orbit/Jasper/b.png", 2, [(WILLOW, "Jasper")])
            named("events/party/c.png", 3, [(KESTREL, "Nettle"), (WILLOW, "Jasper")])
            _index(conn, root, _picture(root / "d.png", 4))
            insert(conn, "INSERT INTO scans (id, type, state, params, started_at, finished_at) "
                         "VALUES ('s', 'faces', 'succeeded', ?, 0, 1)", (json.dumps({"provider_id": P}),))
            people = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM persons WHERE name IS NOT NULL")}
            conn.commit()
        with closing(gp_store.open_global_db()) as gp:
            for name in ("Nettle", "Jasper"):
                placement.set_primary_folder(gp, lib_id, people[name], name, P, str(root / "orbit" / name))
            gp.commit()
        people_hub.forget()
        yield client, root


def _people(client) -> dict:
    hub = client.get("/v1/people-view/hub").json()
    assert hub["ready"], hub
    return {p["name"]: p for p in hub["people"] if p["name"]}


def _names(answer) -> set[str]:
    return {f[2] for f in answer["files"]}


def test_a_person_has_their_own_folder_and_every_picture_they_are_in(band):
    client, root = band
    people = _people(client)
    nettle = people["Nettle"]
    assert (nettle["files"], nettle["home_files"], nettle["elsewhere_files"]) == (2, 1, 1)
    assert nettle["home"] == str(root / "orbit" / "Nettle")
    assert nettle["folder_tags"] == ["orbit", "bands"]

    def files(part):
        return _names(client.post("/v1/people-view/files", json={"people": [nettle["id"]], "part": part}).json())

    assert files("all") == {"a.png", "c.png"}
    assert files("home") == {"a.png"}
    assert files("elsewhere") == {"c.png"}


def test_several_people_any_of_them_or_together(band):
    client, _ = band
    people = _people(client)
    ids = [people["Nettle"]["id"], people["Jasper"]["id"]]
    any_of = client.post("/v1/people-view/files", json={"people": ids}).json()
    together = client.post("/v1/people-view/files", json={"people": ids, "together": True}).json()
    assert _names(any_of) == {"a.png", "b.png", "c.png"}
    assert _names(together) == {"c.png"}
    assert together["dirs"][together["files"][0][1]].endswith("party")


def test_tags_are_kept_once_and_found_by_the_group_folder_too(band):
    client, _ = band
    nettle = _people(client)["Nettle"]
    res = client.put("/v1/people-view/people-tags", params={"person": nettle["id"]},
                     json={"tags": [" family ", "Family", "friend", ""]})
    assert res.json()["tags"] == ["family", "friend"]
    hub = client.get("/v1/people-view/hub").json()
    assert {p["name"]: p["tags"] for p in hub["people"]}["Nettle"] == ["family", "friend"]
    chips = {t["name"]: t["count"] for t in hub["tags"]}
    # "orbit" and "bands" are on everyone, so they are no use as chips; the search still finds them.
    assert chips == {"family": 1, "friend": 1}


def test_the_folders_view_walks_from_the_top_to_each_person(band):
    client, root = band
    top = client.get("/v1/people-view/folders").json()
    assert [f["name"] for f in top["folders"]] == ["bands"]
    bands = client.get("/v1/people-view/folders", params={"path": str(root)}).json()
    assert {f["name"]: f["people"] for f in bands["folders"]} == {"events": 0, "orbit": 2}
    assert _names(bands) == {"d.png"}  # the loose picture lies in this folder itself
    orbit = client.get("/v1/people-view/folders", params={"path": str(root / "orbit")}).json()
    people = _people(client)
    assert {f["name"]: f["person"] for f in orbit["folders"]} == {
        "Jasper": people["Jasper"]["id"], "Nettle": people["Nettle"]["id"]}
    assert [c["name"] for c in orbit["crumbs"]] == ["bands", "orbit"]
    everyone = client.get("/v1/people-view/folder-files", params={"path": str(root / "orbit")}).json()
    assert _names(everyone) == {"a.png", "b.png"}


def test_a_folder_gives_its_own_files_or_everything_below_and_zips_them(band, tmp_path):
    client, root = band
    here = client.get("/v1/people-view/folder-files", params={"path": str(root), "below": "false"}).json()
    assert _names(here) == {"d.png"}
    below = client.get("/v1/people-view/folder-files", params={"path": str(root)}).json()
    assert {"a.png", "b.png", "d.png"} <= _names(below)
    dest = tmp_path / "orbit.zip"
    res = client.post("/v1/people-view/export", json={"folder": str(root / "orbit"), "below": True, "to": str(dest)})
    assert res.status_code == 202, res.text
    assert _job(client, res.json()["id"]).state == "succeeded"
    with zipfile.ZipFile(dest) as zf:
        assert sorted(n.rsplit("/", 1)[-1] for n in zf.namelist()) == ["a.png", "b.png"]
    missing = client.post("/v1/people-view/export", json={"folder": str(root / "nowhere"), "to": str(tmp_path / "n.zip")})
    assert missing.status_code == 404


def test_a_new_picture_shows_without_a_restart(band):
    client, root = band
    nettle = _people(client)["Nettle"]
    with closing(open_library_db(root)) as conn:
        file_id = _index(conn, root, _picture(root / "trip" / "e.png", 5))
        teach.add_examples(conn, [_face(conn, file_id, _near(KESTREL))], name="Nettle")
        conn.commit()
    # Changed behind the page (as a scan does): the read answers at once and rebuilds aside.
    assert _people(client)["Nettle"]["files"] == nettle["files"]
    people_hub.settle()
    assert _people(client)["Nettle"]["files"] == nettle["files"] + 1


def test_export_zips_the_files_and_never_replaces_one(band, tmp_path):
    client, _ = band
    nettle = _people(client)["Nettle"]
    dest = tmp_path / "out" / "nettle.zip"
    dest.parent.mkdir()
    res = client.post("/v1/people-view/export", json={"people": [nettle["id"]], "to": str(dest)})
    assert res.status_code == 202, res.text
    job = _job(client, res.json()["id"])
    assert job.state == "succeeded", job.error
    with zipfile.ZipFile(dest) as zf:
        assert sorted(zf.namelist()) == ["Nettle/a.png", "party/c.png"]
    again = client.post("/v1/people-view/export", json={"people": [nettle["id"]], "to": str(dest)})
    assert again.status_code == 422 and "already there" in again.json()["detail"]
    assert not list(dest.parent.glob("*.part"))


def test_the_people_overview_comes_from_the_same_snapshot_with_counts_and_tags(band):
    client, _ = band
    first = client.get("/v1/people-view/overview").json()
    nettle = next(e for e in first["entries"] if e["name"] == "Nettle")
    assert (nettle["files"], nettle["home_files"], nettle["elsewhere_files"]) == (2, 1, 1)
    assert nettle["folder_tags"] == ["orbit", "bands"] and nettle["home"].endswith("Nettle")

    def walk(nodes):
        for n in nodes:
            yield n
            yield from walk(n["subgroups"])

    groups = [n for n in walk(first["tree"]) if n["kind"] == "group"]
    assert groups and all(isinstance(n["files"], int) and n["files"] >= 1 for n in groups)
    assert client.put("/v1/people-view/people-tags", params={"person": nettle["id"]},
                      json={"tags": ["family"]}).status_code == 200
    again = client.get("/v1/people-view/overview").json()
    assert next(e for e in again["entries"] if e["name"] == "Nettle")["tags"] == ["family"]


def test_the_command_line_gives_the_same_answers(band, tmp_path, capsys):
    import json

    from mediamind import cli

    capsys.readouterr()
    assert cli.main(["people", "files", "nettle", "--json"]) == 0
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["files"] == 2
    assert cli.main(["people", "files", "Nettle", "Jasper", "--together", "--json"]) == 0
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["files"] == 1
    assert cli.main(["people", "tag", "Jasper", "--set", "friend, Friend ,family", "--json"]) == 0
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["tags"] == "friend, family"
    assert cli.main(["people", "export", "Wren", "--to", str(tmp_path / "x.zip")]) == 2
    assert cli.main(["people", "export", "Nettle", "--to", str(tmp_path / "x.zip"), "--json"]) == 0
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["files"] == 2


def test_without_the_one_index_the_page_says_so(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_INDEX", "folders")
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        hub = client.get("/v1/people-view/hub").json()
    assert hub["ready"] is False and hub["reason"]
