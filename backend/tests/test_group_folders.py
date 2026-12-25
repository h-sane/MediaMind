"""Folders a group keeps pictures of several of its people in, and a folder picked for a set of
people who are still asked about each time."""

from __future__ import annotations

import pytest

from mediamind.cli import main
from mediamind.core import people_hub, placement

from test_people_hub import band  # noqa: F401  (a fixture)

PAIR = ["Nettle", "Jasper"]


def _group(client):
    people_hub.forget()
    out = client.get("/v1/people-view/person/places", params={"person": "n:nettle"}).json()
    return out, out["groups"][0]


def test_the_nearest_group_is_offered_first_and_a_picture_in_its_folder_is_not_asked_about(tmp_path):
    scene, group = tmp_path / "scene", tmp_path / "scene" / "band"
    homes = [group / "Nettle", group / "Jasper"]
    elsewhere = scene / "Sorrel"
    for folder in (*homes, elsewhere):
        folder.mkdir(parents=True)
    shared = {placement._real(str(scene)): [str(scene / "mixed")], placement._real(str(group)): [str(group / "all")]}

    same = [path for path, _ in placement.shared_for([str(h) for h in homes], shared)]
    across = [path for path, _ in placement.shared_for([str(homes[0]), str(elsewhere)], shared)]
    assert same == [str(group / "all"), str(scene / "mixed")]
    assert across == [str(scene / "mixed")]

    primaries = {"nettle": str(homes[0]), "jasper": str(homes[1])}
    file = placement.NamedFile("lib", scene, 1, "mixed/c.png", {"nettle": "Nettle", "jasper": "Jasper"})
    asked = placement.classify([file], primaries, placement.Rules())[1]
    kept = placement.Rules(shared={placement._real(str(scene)): [str(scene / "mixed")]})
    assert asked and placement.classify([file], primaries, kept) == ([], [])
    assert placement.group_state(file, primaries, kept, set()) is None
    # A rule the user saved still moves it.
    ruled = placement.Rules({"jasper|nettle": placement.GroupRule(str(group / "all"))}, kept.shared)
    assert [m.dest for m in placement.classify([file], primaries, ruled)[0]] == [str(group / "all")]


def test_a_group_folder_is_offered_and_a_pick_survives_asking_each_time(band, capsys):  # noqa: F811
    client, root = band
    orbit, party = str(root / "orbit"), str(root / "events" / "party")
    places, group = _group(client)
    assert group["waiting"] == 1 and group["shared"] == [] and group["group_dir"] == orbit

    put = lambda **body: client.put("/v1/people-view/group-rule", json={"names": PAIR, **body})  # noqa: E731
    assert put(to=party, ask=False).status_code == 200
    assert _group(client)[1]["rule"] == party
    assert put(to=party, ask=True).status_code == 200
    group = _group(client)[1]
    assert (group["rule"], group["picked"], group["waiting"]) == (None, party, 1)

    added = client.put("/v1/people-view/group-folders", json={"group": orbit, "add": party}).json()
    assert added["folders"] == [party]
    places, group = _group(client)
    assert group["shared"] == [{"path": party, "group": "orbit"}]
    assert group["waiting"] == 0  # it already lies in a folder of theirs
    assert client.get("/v1/people-view/group-folders", params={"group": orbit}).json()["folders"] == [party]

    assert main(["people", "group-folders", orbit, "--remove", party]) == 0
    assert _group(client)[1]["shared"] == []
