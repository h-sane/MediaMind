"""A move takes only the files of the folder it is asked from (core/placement.inbox_plan)."""

from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.core.faces import teach
from mediamind.store.db import open_library_db
from test_inbox_flow import _file, _wait


def _plan(client, lib, **body):
    job = client.post(f"/v1/libraries/{lib}/inbox/move-plan", json=body).json()
    return _wait(client, lib, job["id"])["result"]


def test_move_takes_only_this_folders_files(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    wedding, bands, home = tmp_path / "Wedding", tmp_path / "BANDS", tmp_path / "Ana"
    for d in (wedding, home, bands / "Ben", bands / "Cy", bands / "Mixed"):
        d.mkdir(parents=True)
    with TestClient(create_app()) as client:
        ids = {d.name: client.post("/v1/libraries", json={"path": str(d)}).json()["id"] for d in (wedding, bands)}
        people = {}
        for root, files in ((wedding, [("w.jpg", "Ana")]),
                            (bands, [("loose_ben.jpg", "Ben"), ("Mixed/ana.jpg", "Ana"), ("Cy/ben.jpg", "Ben")])):
            conn = open_library_db(root)
            for rel, name in files:
                emb = [1, 0, 0, 0] if name == "Ana" else [0, 1, 0, 0]
                people[(root.name, name)] = teach.add_examples(conn, [_file(conn, root, rel, emb)[1]], name=name)
            if root == bands:
                people["Cy"] = teach.add_examples(conn, [_file(conn, root, "Cy/cy.jpg", [0, 0, 1, 0])[1]], name="Cy")
            conn.close()
        for name, folder in (("Ana", home), ("Ben", bands / "Ben")):
            res = client.put(f"/v1/libraries/{ids['BANDS']}/teach/people/{people[('BANDS', name)]}/primary-location",
                             json={"path": str(folder)})
            assert res.status_code == 200, res.text
        client.put(f"/v1/libraries/{ids['BANDS']}/teach/people/{people['Cy']}/primary-location",
                   json={"path": str(bands / "Cy")})

        # One person, from the wedding folder: only the wedding picture.
        assert _plan(client, ids["Wedding"], person="Ana")["moves"] == 1
        ana = people[("Wedding", "Ana")]
        assert client.get(f"/v1/libraries/{ids['Wedding']}/teach/people/{ana}/move-plan").json()["moves"] == 1
        # Everyone, from a folder with nobody's folder inside: nothing leaves it in one click.
        assert _plan(client, ids["Wedding"])["moves"] == 0

        # The parent folder: its loose files go to members' folders; what a member's folder holds
        # stays, and Move everyone never carries Ana out to her folder elsewhere.
        ready = client.get(f"/v1/libraries/{ids['BANDS']}/inbox/ready").json()
        assert ready["ready_total"] == 1
        assert {p["name"]: p["ready"] for p in ready["people"]} == {"Ben": 1, "Ana": 1}
        # The members' own folders inside BANDS, which the page leaves out; Ana's is elsewhere.
        assert ready["homes"] == ["Ben", "Cy"]
        assert client.get(f"/v1/libraries/{ids['Wedding']}/inbox/ready").json()["homes"] == []
        assert _plan(client, ids["BANDS"])["moves"] == 1
        # Narrowed to a subfolder: only what is under it.
        assert _plan(client, ids["BANDS"], person="Ben", under="Mixed")["moves"] == 0
        assert _plan(client, ids["BANDS"], person="Ana", under="Mixed")["moves"] == 1
