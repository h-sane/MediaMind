"""Pictures of two or more members on a member's page, and asking about group pictures again.

The maintainer, 2026-12-14: a member's page in a group folder still listed files with nothing to
move, and every one of them had two or more members in it. Before the group "remember" box
defaulted off, one answer to a group picture was saved for every picture of exactly the same
people, so those pictures were left where they were (or put in a group folder) without the user
being asked. They are no one's own folder, so each member's page kept showing them. /inbox/ready
now says, per person, where their group pictures stand, so the page can leave them out and say
why; /teach/groups/ask-again brings answered ones back to Group pictures."""

from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.core import placement
from mediamind.core.faces import teach
from mediamind.store import global_people as gp_store
from mediamind.store.db import open_library_db
from test_people_folders import _face, _file

A = [1, 0, 0, 0]
B = [0, 1, 0, 0]
C = [0, 0, 1, 0]


def _setup(tmp_path, monkeypatch, client):
    """PRISM is a group folder with Kestrel's and Willow's own folders inside it. Loose in it:
    three pictures of Kestrel and Willow together, one of Kestrel alone, one of Kestrel with
    Yucca (no folder), and one of the pair already in Willow's folder."""
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    prism = tmp_path / "PRISM"
    (prism / "KESTREL").mkdir(parents=True)
    (prism / "WILLOW").mkdir()
    lib = client.post("/v1/libraries", json={"path": str(prism)}).json()["id"]
    conn = open_library_db(prism)
    f = {n: _file(conn, prism, p) for n, p in (
        ("pair1", "pair1.jpg"), ("pair2", "pair2.jpg"), ("pair3", "stage/pair3.jpg"), ("alone", "alone.jpg"),
        ("with_yucca", "with_yucca.jpg"), ("at_home", "WILLOW/pair_home.jpg"))}
    kestrel = teach.add_examples(conn, [_face(conn, f[n], 0, A) for n in (
        "pair1", "pair2", "pair3", "alone", "with_yucca", "at_home")], name="Kestrel")
    willow = teach.add_examples(conn, [_face(conn, f[n], 200, B) for n in ("pair1", "pair2", "pair3", "at_home")],
                                name="Willow")
    teach.add_examples(conn, [_face(conn, f["with_yucca"], 200, C)], name="Yucca")
    conn.commit()
    conn.close()
    for pid, folder in ((kestrel, prism / "KESTREL"), (willow, prism / "WILLOW")):
        assert client.put(f"/v1/libraries/{lib}/teach/people/{pid}/primary-location",
                          json={"path": str(folder)}).status_code == 200
    placement.forget_named_files()
    return lib, f


def _groups(client, lib, name, **params):
    people = {p["name"]: p for p in client.get(f"/v1/libraries/{lib}/inbox/ready", params=params).json()["people"]}
    return {k: sorted(v) for k, v in people[name]["groups"].items()}


def test_a_members_group_pictures_are_listed_by_where_they_stand(tmp_path, monkeypatch):
    with TestClient(create_app()) as client:
        lib, _ = _setup(tmp_path, monkeypatch, client)
        # In a subfolder too; Kestrel and Yucca is asked about, since Kestrel has a folder.
        assert _groups(client, lib, "Kestrel") == {
            "waiting": ["pair1.jpg", "pair2.jpg", "stage/pair3.jpg", "with_yucca.jpg"],
            "answered": [], "rule": [], "no_folder": []}
        # The picture already in Willow's folder is home: in nobody's list.
        assert _groups(client, lib, "Willow")["waiting"] == ["pair1.jpg", "pair2.jpg", "stage/pair3.jpg"]
        # Kestrel alone is not a group picture: Move takes it.
        assert "alone.jpg" not in sum(_groups(client, lib, "Kestrel").values(), [])
        # Scoped to a subfolder like the rest of the counts.
        assert _groups(client, lib, "Kestrel", under="stage")["waiting"] == ["stage/pair3.jpg"]


def test_one_remembered_answer_leaves_the_others_answered_until_asked_again(tmp_path, monkeypatch):
    with TestClient(create_app()) as client:
        lib, f = _setup(tmp_path, monkeypatch, client)
        # Answered once with "remember" (the box used to be on by itself): left here, all three.
        res = client.post(f"/v1/libraries/{lib}/teach/groups/place",
                          json={"file_id": f["pair1"], "choice": "stay", "remember": True})
        assert res.status_code == 200
        assert {g["path"] for g in client.get(f"/v1/libraries/{lib}/teach/groups").json()} == {"with_yucca.jpg"}
        groups = _groups(client, lib, "Kestrel")
        assert groups["answered"] == ["pair1.jpg", "pair2.jpg", "stage/pair3.jpg"]
        assert groups["waiting"] == ["with_yucca.jpg"]
        # Nothing of them moves: the person's Move has nothing of these to take.
        people = {p["name"]: p for p in client.get(f"/v1/libraries/{lib}/inbox/ready").json()["people"]}
        assert people["Kestrel"]["ready"] == 1  # alone.jpg only

        # Ask again: the answers and the saved rule are forgotten; nothing moves.
        res = client.post(f"/v1/libraries/{lib}/teach/groups/ask-again",
                          json={"paths": ["pair1.jpg", "pair2.jpg", "stage\\pair3.jpg", "alone.jpg"]})
        assert res.json() == {"pictures": 3, "rules": 1}
        assert sorted(g["path"] for g in client.get(f"/v1/libraries/{lib}/teach/groups").json()) == [
            "pair1.jpg", "pair2.jpg", "stage/pair3.jpg", "with_yucca.jpg"]
        assert _groups(client, lib, "Kestrel")["answered"] == []
        gp = gp_store.open_global_db()
        assert placement.group_rules(gp) == {}
        gp.close()
        assert (tmp_path / "PRISM" / "pair1.jpg").exists()


def test_pictures_put_in_a_group_folder_are_answered_and_can_be_asked_again(tmp_path, monkeypatch):
    with TestClient(create_app()) as client:
        lib, f = _setup(tmp_path, monkeypatch, client)
        res = client.post(f"/v1/libraries/{lib}/teach/groups/place",
                          json={"file_id": f["pair1"], "choice": "new", "folder_name": "DUO", "remember": True})
        assert res.status_code == 200 and res.json()["moved"] == 3
        placement.forget_named_files()
        groups = _groups(client, lib, "Kestrel")
        # The group folder is nobody's own folder: they stay on the page unless the page knows.
        assert groups["answered"] == ["DUO/pair1.jpg", "DUO/pair2.jpg", "DUO/pair3.jpg"]
        res = client.post(f"/v1/libraries/{lib}/teach/groups/ask-again", json={"paths": ["DUO/pair2.jpg"]})
        assert res.json() == {"pictures": 1, "rules": 1}
        assert [g["path"] for g in client.get(f"/v1/libraries/{lib}/teach/groups").json()
                if g["path"].startswith("DUO")] == ["DUO/pair2.jpg"]
