"""People from another group whose pictures lie in a group folder: listed as guests, and moved
out to their own folder only after the user looked at the pictures.

The maintainer, 2026-12-14: in a group folder, people from outside the group whose pictures and
videos are found there should show as guests. Files that still need checking stay to check; once
the user has checked and confirmed a file, it is ready to move to that person's own folder, and
the page offers the move. Nothing leaves the folder on the sort's word alone."""

from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.core import placement
from mediamind.core.faces import teach
from mediamind.store.db import open_library_db
from test_inbox_flow import _file, _wait

A = [1, 0, 0, 0]
B = [0, 1, 0, 0]


def _setup(tmp_path, monkeypatch, client):
    """PRISM is a group folder with Kestrel's own folder inside it. Willow belongs to ORBIT,
    another folder. In PRISM itself: one picture of Kestrel, and three of Willow: one Willow
    was named in by the user, two the sort named."""
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    prism, orbit = tmp_path / "PRISM", tmp_path / "ORBIT"
    (prism / "KESTREL").mkdir(parents=True)
    (orbit / "WILLOW").mkdir(parents=True)
    lib = client.post("/v1/libraries", json={"path": str(prism)}).json()["id"]
    conn = open_library_db(prism)
    _, k = _file(conn, prism, "kestrel.jpg", A)
    _, w3 = _file(conn, prism, "willow3.jpg", B)
    _, w1 = _file(conn, prism, "willow1.jpg", B)
    _, w2 = _file(conn, prism, "willow2.jpg", B)
    kestrel = teach.add_examples(conn, [k], name="Kestrel")
    willow = teach.add_examples(conn, [w3], name="Willow")
    conn.executemany("UPDATE main.faces SET person_id = ? WHERE id = ?", [(willow, w1), (willow, w2)])  # the sort's names
    conn.commit()
    conn.close()
    for pid, folder in ((kestrel, prism / "KESTREL"), (willow, orbit / "WILLOW")):
        assert client.put(f"/v1/libraries/{lib}/teach/people/{pid}/primary-location",
                          json={"path": str(folder)}).status_code == 200
    placement.forget_named_files()
    return lib, prism, orbit, willow


def _people(client, lib):
    return {p["name"]: p for p in client.get(f"/v1/libraries/{lib}/inbox/ready").json()["people"]}


def test_someone_whose_folder_is_elsewhere_is_a_guest(tmp_path, monkeypatch):
    with TestClient(create_app()) as client:
        lib, _, _, willow = _setup(tmp_path, monkeypatch, client)
        people = {p["name"]: p for p in client.get(f"/v1/libraries/{lib}/teach/people").json()}
        # Willow has more files here than Kestrel, but the Willow folder is elsewhere: a guest.
        assert people["Willow"]["guest"] is True and people["Kestrel"]["guest"] is False
        # The user's own word still wins.
        client.put(f"/v1/libraries/{lib}/teach/people/{willow}/membership", json={"membership": "member"})
        people = {p["name"]: p for p in client.get(f"/v1/libraries/{lib}/teach/people").json()}
        assert people["Willow"]["guest"] is False


def test_a_guests_files_wait_until_the_user_confirms_them(tmp_path, monkeypatch):
    with TestClient(create_app()) as client:
        lib, prism, orbit, _ = _setup(tmp_path, monkeypatch, client)
        ready = client.get(f"/v1/libraries/{lib}/inbox/ready").json()
        people = {p["name"]: p for p in ready["people"]}
        assert (people["Kestrel"]["ready"], people["Kestrel"]["leaving"], people["Kestrel"]["confirm"]) == (1, False, [])
        # The one the user named is ready; the sort's two wait for a look.
        assert (people["Willow"]["ready"], people["Willow"]["leaving"]) == (1, True)
        assert sorted(people["Willow"]["confirm"]) == ["willow1.jpg", "willow2.jpg"]
        assert (ready["ready_total"], ready["guests_ready_total"], ready["confirm_total"]) == (1, 1, 2)
        here = client.get(f"/v1/libraries/{lib}/teach/stats").json()["here"]
        assert (here["ready"], here["ready_elsewhere"], here["confirm"]) == (1, 1, 2)

        # Confirmed: only files where Willow is named count.
        res = client.post(f"/v1/libraries/{lib}/inbox/confirm",
                          json={"person": "Willow", "paths": ["willow1.jpg", "kestrel.jpg", "gone.jpg"]})
        assert res.json() == {"confirmed": 1}
        ready = client.get(f"/v1/libraries/{lib}/inbox/ready").json()
        assert (ready["guests_ready_total"], ready["confirm_total"]) == (2, 1)
        assert _people(client, lib)["Willow"]["confirm"] == ["willow2.jpg"]

        # "Move everyone" keeps to the folder; the guests' move is its own step and takes only
        # what was confirmed.
        everyone = _wait(client, lib, client.post(f"/v1/libraries/{lib}/inbox/move", json={}).json()["id"])["result"]
        assert everyone["moved"] == 1 and (prism / "KESTREL" / "kestrel.jpg").exists()
        guests = _wait(client, lib, client.post(f"/v1/libraries/{lib}/inbox/move", json={"guests": True}).json()["id"])["result"]
        assert guests["moved"] == 2
        assert sorted(p.name for p in (orbit / "WILLOW").iterdir()) == ["willow1.jpg", "willow3.jpg"]
        assert (prism / "willow2.jpg").exists()

        # Willow's own Move takes only confirmed files too.
        assert _wait(client, lib, client.post(f"/v1/libraries/{lib}/inbox/move",
                                              json={"person": "Willow"}).json()["id"])["result"]["moved"] == 0
        assert (prism / "willow2.jpg").exists()


def test_an_inbox_needs_no_confirming(tmp_path, monkeypatch):
    with TestClient(create_app()) as client:
        lib, _, _, _ = _setup(tmp_path, monkeypatch, client)
        assert client.put(f"/v1/libraries/{lib}/role", json={"role": "inbox"}).status_code == 200
        ready = client.get(f"/v1/libraries/{lib}/inbox/ready").json()
        willow = {p["name"]: p for p in ready["people"]}["Willow"]
        assert (willow["ready"], willow["confirm"], willow["leaving"]) == (3, [], False)
        assert (ready["guests_ready_total"], ready["confirm_total"]) == (0, 0)
        assert client.get(f"/v1/libraries/{lib}/teach/stats").json()["here"]["confirm"] == 0


def test_suggestions_count_only_what_may_move(tmp_path, monkeypatch):
    """"Move from all folders" on Suggestions counts what its move would take: not the files of
    a guest that still wait for the user."""
    with TestClient(create_app()) as client:
        lib, *_ = _setup(tmp_path, monkeypatch, client)

        def everywhere():
            got = client.get("/v1/people/ready-everywhere").json()["people"]
            return {p["name"]: p["ready"] for p in got}

        assert everywhere().get("Willow") == 1  # the file the user named; two wait
        client.post(f"/v1/libraries/{lib}/inbox/confirm", json={"person": "Willow", "paths": ["willow1.jpg"]})
        placement.forget_named_files()
        assert everywhere().get("Willow") == 2


def test_only_the_picked_people_move_and_undo_puts_them_all_back(tmp_path, monkeypatch):
    """Suggestions: several people ticked, one move, one Undo."""
    with TestClient(create_app()) as client:
        lib, prism, orbit, _ = _setup(tmp_path, monkeypatch, client)

        def move(**body):
            return _wait(client, lib, client.post(f"/v1/libraries/{lib}/inbox/move", json=body).json()["id"])["result"]

        assert move(people=[])["moved"] == 0
        assert move(people=["kestrel"])["moved"] == 1
        assert (prism / "KESTREL" / "kestrel.jpg").exists() and (prism / "willow3.jpg").exists()
        client.post("/v1/global/moves/undo")
        assert (prism / "kestrel.jpg").exists()

        both = move(people=["Willow", "Kestrel"], groups=True)
        assert both["moved"] == 2 and (orbit / "WILLOW" / "willow3.jpg").exists()
        assert (prism / "willow1.jpg").exists()  # the sort's name, nobody confirmed it
        assert client.post("/v1/global/moves/undo", params={"manifest": both["manifest_path"]}).json()["ok"]
        assert (prism / "willow3.jpg").exists() and (prism / "kestrel.jpg").exists()
        res = client.post(f"/v1/libraries/{lib}/inbox/move", json={"people": ["Willow"], "guests": True})
        assert res.status_code == 422
