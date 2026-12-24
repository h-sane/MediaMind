"""Why each picture or video still lies loose in a folder, and group answers that are remembered
only when the user asks for that.

The maintainer, 2026-12-14: Who's who said every file was sorted and nothing was left to move, yet
the folder itself still held loose pictures and videos. "Sorted" only meant someone in the file
was named. /teach/stats now also says, for the files lying in the folder itself, why each one is
still there. And a group picture answered once was settled for every picture of the same people
without the user ticking "do the same for every picture of exactly these people"."""

from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.core import placement
from mediamind.core.faces import teach
from mediamind.store import global_people as gp_store
from mediamind.store import rejected_matches
from mediamind.store.db import open_library_db
from test_people_folders import _face, _file

A = [1, 0, 0, 0]
B = [0, 1, 0, 0]
C = [0, 0, 1, 0]
D = [0, 0, 0, 1]


def _setup(tmp_path, monkeypatch, client):
    """BANDS is the scanned folder; PRISM is the folder on screen. Kestrel's folder is inside
    PRISM, Willow's is outside it, Yucca and Zinnia have none."""
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    bands = tmp_path / "BANDS"
    (bands / "PRISM" / "KESTREL").mkdir(parents=True)
    (bands / "WILLOW").mkdir()
    lib = client.post("/v1/libraries", json={"path": str(bands)}).json()["id"]
    conn = open_library_db(bands)
    f = {n: _file(conn, bands, f"PRISM/{n}.jpg") for n in (
        "kestrel", "willow", "yucca", "kestrel_and_stranger", "kestrel_yucca", "yucca_zinnia",
        "kestrel_willow", "stranger", "landscape", "kept", "tagged")}
    home = _file(conn, bands, "PRISM/KESTREL/home.jpg")
    deeper = _file(conn, bands, "PRISM/sub/deeper.jpg")
    kestrel = teach.add_examples(conn, [_face(conn, f[n], 0, A) for n in (
        "kestrel", "kestrel_and_stranger", "kestrel_yucca", "kestrel_willow")] + [_face(conn, home, 0, A)],
        name="Kestrel")
    willow = teach.add_examples(conn, [_face(conn, f["willow"], 0, B), _face(conn, f["kestrel_willow"], 200, B)],
                                name="Willow")
    teach.add_examples(conn, [_face(conn, f["yucca"], 0, C), _face(conn, f["kestrel_yucca"], 200, C),
                              _face(conn, f["yucca_zinnia"], 0, C), _face(conn, deeper, 0, C)], name="Yucca")
    teach.add_examples(conn, [_face(conn, f["yucca_zinnia"], 200, D)], name="Zinnia")
    _face(conn, f["kestrel_and_stranger"], 200, D)  # a face nobody named, as big as Kestrel's
    _face(conn, f["stranger"], 0, D)
    conn.commit()
    conn.close()
    for pid, folder in ((kestrel, bands / "PRISM" / "KESTREL"), (willow, bands / "WILLOW")):
        res = client.put(f"/v1/libraries/{lib}/teach/people/{pid}/primary-location", json={"path": str(folder)})
        assert res.status_code == 200, res.text
    assert client.post(f"/v1/libraries/{lib}/teach/no-faces/answer", json={"paths": ["PRISM/kept.jpg"]}).status_code == 200
    assert client.post(f"/v1/libraries/{lib}/teach/no-faces/answer",
                       json={"paths": ["PRISM/tagged.jpg"], "person": "Kestrel"}).status_code == 200
    gp = gp_store.open_global_db()
    placement.set_group_rule(gp, ["Kestrel", "Willow"], None)  # "leave them here", remembered
    gp.close()
    placement.forget_named_files()
    return lib, bands


def test_every_loose_file_in_the_folder_has_a_reason(tmp_path, monkeypatch):
    with TestClient(create_app()) as client:
        lib, _ = _setup(tmp_path, monkeypatch, client)
        stats = client.get(f"/v1/libraries/{lib}/teach/stats", params={"under": "PRISM"}).json()
        # The old counts stay as they were: every file under PRISM, sub-folders included.
        assert (stats["total"], stats["sorted"], stats["unsorted"], stats["no_faces"]) == (13, 10, 1, 2)
        assert stats["here"] == {
            "files": 11,            # lying in PRISM itself: not home.jpg, not sub/deeper.jpg
            "home": 0,
            "ready": 1,             # Kestrel alone: Move takes it into KESTREL, inside PRISM
            "ready_elsewhere": 1,   # Willow alone: her folder is outside PRISM
            "confirm": 0,           # the Willow file there was named by the user: nothing to confirm
            "check": 1,             # Kestrel and a face nobody named
            "no_folder": 1,         # Yucca alone: no folder yet
            "groups_waiting": 2,    # Kestrel and Yucca; Yucca and Zinnia, though neither has a folder
            "groups_no_folder": 0,  # kept for the app: every group picture is a question
            "groups_kept": 1,       # Kestrel and Willow: "leave them here", remembered
            "added_no_move": 1,     # no face, added to Kestrel: tagged, never moved
            "unnamed": 1,           # a face nobody named
            "no_faces": 1,
            "kept": 1,              # no face, kept where it is
            "copies": 0,
            "ignored": 0,
        }
        # The reasons cover every file lying there.
        here = stats["here"]
        assert here["files"] == sum(v for k, v in here.items() if k != "files")


def test_the_folders_own_person_files_count_as_home(tmp_path, monkeypatch):
    with TestClient(create_app()) as client:
        lib, _ = _setup(tmp_path, monkeypatch, client)
        here = client.get(f"/v1/libraries/{lib}/teach/stats", params={"under": "PRISM/KESTREL"}).json()["here"]
        assert here["files"] == 1 and here["home"] == 1
        assert sum(v for k, v in here.items() if k not in ("files", "home")) == 0
        top = client.get(f"/v1/libraries/{lib}/teach/stats").json()["here"]
        assert top["files"] == 0  # nothing lies in BANDS itself


def test_an_inbox_moves_everything_wherever_the_folder_is(tmp_path, monkeypatch):
    with TestClient(create_app()) as client:
        lib, _ = _setup(tmp_path, monkeypatch, client)
        assert client.put(f"/v1/libraries/{lib}/role", json={"role": "inbox"}).status_code == 200
        here = client.get(f"/v1/libraries/{lib}/teach/stats", params={"under": "PRISM"}).json()["here"]
        assert (here["ready"], here["ready_elsewhere"]) == (2, 0)


def test_a_group_answer_is_remembered_only_when_asked(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    prism = tmp_path / "PRISM"
    (prism / "KESTREL").mkdir(parents=True)
    with TestClient(create_app()) as client:
        lib = client.post("/v1/libraries", json={"path": str(prism)}).json()["id"]
        conn = open_library_db(prism)
        one, two = _file(conn, prism, "one.jpg"), _file(conn, prism, "two.jpg")
        kestrel = teach.add_examples(conn, [_face(conn, one, 0, A), _face(conn, two, 0, A)], name="Kestrel")
        teach.add_examples(conn, [_face(conn, one, 200, B), _face(conn, two, 200, B)], name="Willow")
        conn.commit()
        conn.close()
        client.put(f"/v1/libraries/{lib}/teach/people/{kestrel}/primary-location", json={"path": str(prism / "KESTREL")})
        assert len(client.get(f"/v1/libraries/{lib}/teach/groups").json()) == 2

        # No "remember" sent: only this picture is answered; the other one is still asked.
        res = client.post(f"/v1/libraries/{lib}/teach/groups/place", json={"file_id": one, "choice": "stay"})
        assert res.status_code == 200 and res.json()["remembered"] is False
        assert [g["file_id"] for g in client.get(f"/v1/libraries/{lib}/teach/groups").json()] == [two]
        gp = gp_store.open_global_db()
        assert placement.group_rules(gp) == {}
        gp.close()

        # Ticked: the rule is kept and the other picture is answered with it.
        res = client.post(f"/v1/libraries/{lib}/teach/groups/place", json={"file_id": two, "choice": "stay", "remember": True})
        assert res.json()["remembered"] is True
        assert client.get(f"/v1/libraries/{lib}/teach/groups").json() == []


def test_the_command_line_says_the_same(tmp_path, monkeypatch, capsys):
    from mediamind import cli

    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))  # the app and the CLI share it
    with TestClient(create_app()) as client:
        lib, bands = _setup(tmp_path, monkeypatch, client)
        api = client.get(f"/v1/libraries/{lib}/teach/stats", params={"under": "PRISM"}).json()["here"]
    capsys.readouterr()
    assert cli.main(["folder", "loose", str(bands), "--under", "PRISM", "--json"]) == 0
    import json
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert {k: out[k] for k in api} == api


def test_the_header_counts_a_name_answered_no_as_unnamed(tmp_path, monkeypatch):
    """The header said 964 of 1,057 were sorted while the people's lists held 869: a file whose only
    name had been answered No still counted as sorted. Both now use one rule."""
    with TestClient(create_app()) as client:
        lib, bands = _setup(tmp_path, monkeypatch, client)
        conn = open_library_db(bands)
        before = placement.file_stats(conn, "PRISM")
        row = conn.execute("SELECT f.provider_id, f.bbox_x1, f.bbox_y1, f.bbox_x2, f.bbox_y2, f.person_id, fi.content_hash"
                           " FROM faces f JOIN files fi ON fi.id = f.file_id WHERE fi.path = 'PRISM/kestrel.jpg'").fetchone()
        rejected_matches.record(conn, row["content_hash"], row["provider_id"],
                                (row["bbox_x1"], row["bbox_y1"], row["bbox_x2"], row["bbox_y2"]), row["person_id"])
        # Named by the sort, not by the user: the user's own naming would outweigh the No.
        conn.execute("DELETE FROM main.face_assignments WHERE content_hash = ? AND person_id = ?",
                     (row["content_hash"], row["person_id"]))
        conn.commit()
        after = placement.file_stats(conn, "PRISM")
        conn.close()
        assert (after["sorted"], after["unsorted"]) == (before["sorted"] - 1, before["unsorted"] + 1)
