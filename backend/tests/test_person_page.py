"""One person's page (docs/PEOPLE_TAB_V4_DESIGN.md): their files by folder with the reason each lies
there, what they are known by, answers about it, and moving their files home."""

from __future__ import annotations

import json
import threading
from contextlib import closing
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.core import marks, people_hub, person_faces, person_page, placement, who
from mediamind.core.faces import teach
from mediamind.core.kept_answers import KEPT_HEADER
from mediamind.store import face_writes
from mediamind.store import global_people as gp_store
from mediamind.store.db import open_library_db
from mediamind.store.unified_overview import app_wide

from conftest import insert
from test_arrivals import P, _face, _index, _job, _picture, _pm, _register

AXES = np.eye(64, dtype=np.float32)
NETTLE, JASPER, OTHER = AXES[0], AXES[1], AXES[2]


def _like(whose, how_much: float, own: int):
    return (whose * how_much + AXES[own] * (1 - how_much ** 2) ** 0.5).astype(np.float32)


class Band:
    """bands/orbit/Nettle and bands/orbit/Jasper are their own folders; bands/inbox holds a picture
    of Nettle alone and one of both; bands/crew has Fern and Moss."""

    def __init__(self, client, root):
        self.client, self.root, self.files, self.faces = client, root, {}, {}
        self.lib_id = _register(client, root)

    def add(self, conn, rel: str, seed: int, *people):
        """`people`: (face, name or None); None leaves the face for the matching."""
        file_id = self.files[rel] = _index(conn, self.root, _picture(self.root / rel, seed))
        for i, (vector, name) in enumerate(people):
            face = _face(conn, file_id, vector, x=i * 120)
            self.faces[rel, i] = face
            if name:
                teach.add_examples(conn, [face], name=name)
        return file_id

    def get(self, path: str, **params):
        res = self.client.get(f"/v1/people-view/{path}", params=params)
        assert res.status_code == 200, res.text
        return res.json()

    def post(self, path: str, code: int = 200, **body):
        res = self.client.post(f"/v1/people-view/{path}", json=body)
        assert res.status_code == code, res.text
        return res.json()

    def done(self, job: dict):
        job = _job(self.client, job["id"])
        assert job.state == "succeeded", job.error
        return job.result

    def person_of(self, face) -> str | None:
        with closing(app_wide()) as conn:
            r = conn.execute("SELECT p.name FROM faces f LEFT JOIN persons p ON p.id = f.person_id WHERE f.id = ?", (face,))
            return r.fetchone()[0]

    def homes(self, **folders):
        with closing(open_library_db(self.root)) as conn:
            ids = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM persons WHERE name IS NOT NULL")}
        with closing(gp_store.open_global_db()) as gp:
            for name, folder in folders.items():
                placement.set_primary_folder(gp, self.lib_id, ids[name], name, P, str(self.root / folder))
            gp.commit()
        people_hub.forget()


@pytest.fixture
def band(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_INDEX", "unified")
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        b = Band(client, tmp_path / "bands")
        with closing(open_library_db(b.root)) as conn:
            for i in range(3):
                b.add(conn, f"orbit/Nettle/a{i}.png", 1 + i, (_like(NETTLE, 0.7, 10 + i), "Nettle"))
            b.add(conn, "orbit/Jasper/b.png", 5, (_like(JASPER, 0.9, 20), "Jasper"))
            b.add(conn, "inbox/alone.png", 6, (_like(NETTLE, 0.7, 14), "Nettle"))
            b.add(conn, "inbox/both.png", 7, (_like(NETTLE, 0.7, 15), "Nettle"), (_like(JASPER, 0.9, 21), "Jasper"))
            b.add(conn, "crew/Fern/c.png", 8, (AXES[30], "Fern"))
            b.add(conn, "crew/Moss/d.png", 9, (AXES[31], "Moss"))
            insert(conn, "INSERT INTO scans (id, type, state, params, started_at, finished_at) "
                         "VALUES ('s', 'faces', 'succeeded', ?, 0, 1)", (json.dumps({"provider_id": P}),))
            conn.commit()
        b.homes(Nettle="orbit/Nettle", Jasper="orbit/Jasper", Fern="crew/Fern", Moss="crew/Moss")
        yield b


def test_the_page_groups_files_by_folder_and_knows_who_lives_beside_them(band):
    page = band.get("person", person="n:nettle")
    dirs = {d["name"]: d for d in page["dirs"]}
    assert dirs["Nettle"]["own"] and not dirs["inbox"]["own"]
    where = {f[2]: page["dirs"][f[1]]["name"] for f in page["files"]}
    assert where == {"a0.png": "Nettle", "a1.png": "Nettle", "a2.png": "Nettle", "alone.png": "inbox", "both.png": "inbox"}
    assert [page["people"][i]["name"] for i, _ in page["with"]] == ["Jasper"]
    near, above = page["relations"]
    brief = page["briefs"]
    assert (near["name"], [brief[i]["name"] for i in near["people"]]) == ("orbit", ["Jasper"])
    assert (above["name"], [g["name"] for g in above["groups"]]) == ("bands", ["crew"])
    hub = band.get("hub")
    assert {(f["name"], f["total"]) for f in hub["families"]} == {("bands", 4), ("orbit", 2), ("crew", 2)}


def test_every_file_says_why_it_lies_where_it_does_and_a_group_rule_changes_it(band):
    f = band.files
    seen = band.get("person/places", person="n:nettle")
    assert {seen["why"][str(f[f"orbit/Nettle/a{i}.png"])] for i in range(3)} == {"home"}
    assert seen["why"][str(f["inbox/alone.png"])] == "ready"
    assert seen["why"][str(f["inbox/both.png"])] == "group"
    group, = seen["groups"]
    assert (group["names"], group["waiting"], group["rule"]) == (["Jasper", "Nettle"], 1, None)
    assert group["suggested"].endswith("orbit")
    jasper = str(band.root / "orbit" / "Jasper")
    assert band.client.put("/v1/people-view/group-rule", json={"names": ["Nettle", "Jasper"], "to": jasper}).status_code == 200
    seen = band.get("person/places", person="n:nettle")
    assert seen["why"][str(f["inbox/both.png"])] == "ready_group" and seen["groups"][0]["rule"] == jasper
    band.client.put("/v1/people-view/group-rule", json={"names": ["Nettle", "Jasper"]})
    assert band.get("person/places", person="n:nettle")["groups"][0]["rule"] is None


def test_moving_their_files_home_shows_the_plan_first_and_can_be_undone(band):
    ids = [band.files["inbox/alone.png"], band.files["inbox/both.png"], band.files["orbit/Nettle/a0.png"]]
    plan = band.post("person/move-plan", person="n:nettle", files=ids)
    assert (plan["moves"], plan["already_there"], plan["group"], plan["with"]) == (2, 1, 1, ["Jasper"])
    assert (band.root / "inbox/alone.png").exists()
    late = band.post("person/move", 409, person="n:nettle", files=ids, expected_plan_hash="something else")
    assert "changed" in late["detail"]
    result = band.done(band.post("person/move", 202, person="n:nettle", files=ids, expected_plan_hash=plan["plan_hash"]))
    assert (result["moved"], result["errors"]) == (2, [])
    home = band.root / "orbit" / "Nettle"
    assert (home / "alone.png").exists() and not (band.root / "inbox/alone.png").exists()
    page = band.get("person", person="n:nettle")
    assert {page["dirs"][f[1]]["name"] for f in page["files"]} == {"Nettle"}
    # Placed by hand: Group pictures has nothing to ask about it any more.
    assert "group" not in band.get("person/places", person="n:nettle")["why"].values()
    undone = band.client.post("/v1/global/moves/undo", params={"manifest": result["manifest_path"]})
    assert undone.status_code == 200, undone.text
    assert (band.root / "inbox/alone.png").exists() and not (home / "alone.png").exists()


def test_a_copy_of_what_is_there_already_is_not_moved(band):
    data = (band.root / "orbit/Nettle/a0.png").read_bytes()
    with closing(open_library_db(band.root)) as conn:
        (band.root / "inbox/again.png").write_bytes(data)
        again = _index(conn, band.root, band.root / "inbox/again.png")
        teach.add_examples(conn, [_face(conn, again, _like(NETTLE, 0.7, 10))], name="Nettle")
        conn.commit()
    people_hub.forget()
    result = band.done(band.post("person/move", 202, person="n:nettle", files=[again]))
    assert result["moved"] == 0 and result["to_duplicates"]
    assert (band.root / "inbox/again.png").exists()
    assert band.get("person/places", person="n:nettle")["why"][str(again)] == "copy"


def _with_filed(band, **faces):
    """More pictures in the inbox, sorted by the matching: name -> face."""
    with closing(open_library_db(band.root)) as conn:
        for i, (name, vector) in enumerate(faces.items()):
            band.add(conn, f"inbox/{name}.png", 40 + i, (vector, None))
        conn.commit()
        teach.apply_teaching(conn, P)
    people_hub.forget()


def test_the_examples_and_what_each_brought_in_are_shown(band):
    with closing(open_library_db(band.root)) as conn:  # confirmed as Fern, but looks like nobody else of theirs
        band.add(conn, "inbox/wrong.png", 30, (OTHER, "Fern"))
        conn.commit()
    wrong = band.faces["inbox/wrong.png", 0]
    _with_filed(band, like_them=_like(AXES[30], 0.95, 50), like_wrong=_like(OTHER, 0.95, 51))
    seen = band.get("person/faces", person="n:fern")
    assert (seen["looks"], {e["face_id"]: (e["learn"], e["odd"], e["decides"]) for e in seen["examples"]}) == (
        2, {wrong: (True, True, 1), band.faces["crew/Fern/c.png", 0]: (True, True, 1)})
    brought = next(e for e in seen["filed"] if e["face_id"] == band.faces["inbox/like_wrong.png", 0])
    assert brought["near"] == wrong and brought["library_id"] == band.lib_id
    numbers = band.get("insights")["people"]
    fern = next(p for p in band.get("hub")["people"] if p["name"] == "Fern")
    assert numbers[fern["id"]] == {"examples": 2, "left_out": 0, "filed": 2, "questions": 0, "looks": 2}
    assert len(seen["filed"]) == 2 and seen["questions"] == []

    # One click: it stops teaching, keeps its name, and what came in because of it goes.
    done = band.post("person/answer", person="n:fern", faces=[wrong], say="leave_out")
    assert done["changed"] == 1 and band.done(done["job"])["taken_back"] == 1
    assert band.person_of(wrong) == "Fern"
    assert band.person_of(band.faces["inbox/like_wrong.png", 0]) is None
    assert band.person_of(band.faces["inbox/like_them.png", 0]) == "Fern"
    seen = band.get("person/faces", person="n:fern")
    assert [e["face_id"] for e in seen["examples"] if not e["learn"]] == [wrong]
    # And back again, with what it had brought in.
    band.done(band.post("person/answer", person="n:fern", faces=[wrong], say="learn")["job"])
    assert band.person_of(band.faces["inbox/like_wrong.png", 0]) == "Fern"


def test_yes_no_and_someone_else_from_the_page(band):
    _with_filed(band, one=_like(NETTLE, 0.9, 50), two=_like(NETTLE, 0.9, 51), three=_like(NETTLE, 0.9, 52))
    one, two, three = (band.faces[f"inbox/{n}.png", 0] for n in ("one", "two", "three"))
    assert {band.person_of(f) for f in (one, two, three)} == {"Nettle"}
    band.done(band.post("person/answer", person="n:nettle", faces=[one], say="yes")["job"])
    band.done(band.post("person/answer", person="n:nettle", faces=[two], say="no")["job"])
    band.done(band.post("person/answer", person="n:nettle", faces=[three], say="someone", name="Jasper")["job"])
    assert (band.person_of(one), band.person_of(two), band.person_of(three)) == ("Nettle", None, "Jasper")
    seen = band.get("person/faces", person="n:nettle")
    assert one in {e["face_id"] for e in seen["examples"]} and seen["refused"] == 2
    band.post("person/answer", 422, person="n:nettle", faces=[one], say="someone")
    band.post("person/answer", 404, person="n:nobody", faces=[one], say="yes")


def test_an_answer_can_be_taken_back(band):
    _with_filed(band, filed=_like(NETTLE, 0.9, 50), hazy=_like(NETTLE, 0.48, 51), given=_like(NETTLE, 0.9, 52))
    filed, hazy, given = (band.faces[f"inbox/{n}.png", 0] for n in ("filed", "hazy", "given"))
    learned, left_out = (band.faces[f"orbit/Nettle/a{i}.png", 0] for i in (0, 1))
    band.post("person/answer", person="n:nettle", faces=[left_out], say="leave_out")

    def known():
        seen = band.get("person/faces", person="n:nettle")
        return ({e["face_id"]: e["learn"] for e in seen["examples"]}, {e["face_id"] for e in seen["filed"]},
                {e["face_id"] for e in seen["questions"]}, seen["refused"])

    def say(**answer) -> str:
        out = band.post("person/answer", person="n:nettle", **answer)
        band.done(out["job"])
        return out["undo"]

    def undo(token):
        band.done(band.post("person/answer/undo", person="n:nettle", undo=token)["job"])

    before = known()
    assert (before[0][learned], before[0][left_out], before[2]) == (True, False, {hazy})
    no = say(faces=[filed, hazy, learned, left_out], say="no")
    assert {band.person_of(f) for f in (filed, learned, left_out)} == {None} and not known()[2] & {filed, hazy}
    undo(no)
    assert known() == before
    for answer in ({"faces": [given], "say": "someone", "name": "Jasper"}, {"faces": [hazy], "say": "yes"}):
        token = say(**answer)
        assert known() != before
        undo(token)
        assert known() == before
    band.post("person/answer/undo", 409, person="n:nettle", undo=token)


def test_quick_answers_are_sorted_by_one_job_at_a_time(band, monkeypatch):
    _with_filed(band, **{f"f{i}": _like(NETTLE, 0.9, 50 + i) for i in range(6)})
    sort, runs, answered = person_faces.recheck, [], threading.Event()
    # Held until every answer is in: a sort between two of them can take a face before it is answered.
    monkeypatch.setattr(person_faces, "recheck", lambda *a, **how: (answered.wait(20), runs.append(how), sort(*a, **how))[-1])
    faces = [band.faces[f"inbox/f{i}.png", 0] for i in range(6)]
    jobs = {band.post("person/answer", person="n:nettle", faces=[f], say="no")["job"]["id"] for f in faces}
    answered.set()
    for job in jobs:
        _job(band.client, job)
    assert len(runs) < 6 and {band.person_of(f) for f in faces} == {None}
    assert set().union(*(how["files"] for how in runs)) == {band.files[f"inbox/f{i}.png"] for i in range(6)}


def test_picked_files_can_be_answered_and_zipped(band, tmp_path):
    _with_filed(band, one=_like(NETTLE, 0.9, 50), two=_like(NETTLE, 0.9, 51))
    ids = [band.files["inbox/one.png"], band.files["inbox/two.png"]]
    job = band.post("export", 202, files=ids, to=str(tmp_path / "picked.zip"))
    assert band.done(job)["files"] == 2
    band.done(band.post("person/answer", person="n:nettle", files=ids, say="no")["job"])
    assert {band.person_of(band.faces[f"inbox/{n}.png", 0]) for n in ("one", "two")} == {None}


def test_refusing_an_open_question_settles_it(band):
    _with_filed(band, hazy=_like(NETTLE, 0.48, 50))
    hazy = band.faces["inbox/hazy.png", 0]
    seen = band.get("person/faces", person="n:nettle")
    assert [q["face_id"] for q in seen["questions"]] == [hazy]
    band.done(band.post("person/answer", person="n:nettle", faces=[hazy], say="no")["job"])
    assert band.get("person/faces", person="n:nettle")["questions"] == []


def test_taking_away_the_last_example_takes_back_what_was_filed_from_it(band):
    _with_filed(band, like_him=_like(JASPER, 0.95, 50))
    like_him = band.faces["inbox/like_him.png", 0]
    assert band.person_of(like_him) == "Jasper"
    his = [band.faces["orbit/Jasper/b.png", 0], band.faces["inbox/both.png", 1]]
    band.done(band.post("person/answer", person="n:jasper", faces=his, say="no")["job"])
    assert band.person_of(like_him) is None


def test_someone_named_without_any_answered_face_keeps_their_faces(band):
    """Named in the People view from a group of faces: nothing to learn from, nothing to take back."""
    with closing(open_library_db(band.root)) as conn:
        person_id = face_writes.add_person(conn, "Person_9", "Sorrel", P)
        file_id = band.add(conn, "inbox/sorrel.png", 60, (AXES[40], None))
        face_writes.set_face_person(conn, band.faces["inbox/sorrel.png", 0], person_id)
        conn.commit()
    people_hub.forget()
    band.done(band.post("person/recheck", 202, person="n:sorrel"))
    assert band.person_of(band.faces["inbox/sorrel.png", 0]) == "Sorrel"
    assert band.get("person/places", person="n:sorrel")["why"] == {str(file_id): "no_folder"}


def test_looking_for_more_asks_about_faces_nobody_named(band):
    with closing(open_library_db(band.root)) as conn:
        band.add(conn, "inbox/new.png", 70, (_like(NETTLE, 0.95, 55), None))
        conn.commit()
    people_hub.forget()
    assert band.done(band.post("person/recheck", 202, person="n:nettle"))["added"] == 0
    assert band.done(band.post("person/recheck", 202, person="n:nettle", more=True))["added"] == 1


def test_a_folder_can_be_made_for_them(band):
    res = band.client.put("/v1/people-view/person/home",
                          json={"person": "n:nettle", "path": str(band.root / "orbit" / "Nettle new"), "create": True})
    assert res.status_code == 200, res.text
    assert (band.root / "orbit" / "Nettle new").is_dir()
    assert next(p for p in band.get("hub")["people"] if p["name"] == "Nettle")["home"].endswith("Nettle new")
    gone = band.client.put("/v1/people-view/person/home", json={"person": "n:nettle", "path": str(band.root / "nowhere")})
    assert gone.status_code == 422


def test_a_page_that_takes_what_there_is_is_told_to_ask_again(band):
    now = band.get("overview")
    assert {e["ref"] for e in now["entries"]} == {"n:nettle", "n:jasper", "n:fern", "n:moss"}
    assert all(e["faces"] and e["last"] for e in now["entries"]) and len(now["families"]) == 3
    marks.bump(marks.WRITTEN)  # the user answered something through the other process
    assert band.client.get("/v1/people-view/overview", params={"kept": True}).headers.get(KEPT_HEADER) == "1"
    assert KEPT_HEADER not in band.client.get("/v1/people-view/overview").headers
    people_hub._snapshot, people_hub._aside = None, None  # as after a start
    first = band.client.get("/v1/people-view/overview", params={"kept": True})
    assert first.headers.get(KEPT_HEADER) == "1" and first.json() == now


def test_a_pin_keeps_what_was_read_of_the_files(band):
    fern = next(e for e in band.get("overview")["entries"] if e["name"] == "Fern")
    read_at, read = people_hub._files
    who_is_who = people_hub._who[1]
    band.post("pins", key=fern["keys"][0])
    after = band.get("overview")
    assert people_hub._files[0] == read_at  # says which of index and folder list was written
    assert people_hub._files[1] is read and people_hub._who[1] is who_is_who
    assert next(e for e in after["entries"] if e["name"] == "Fern")["pinned"]
    assert {(f["name"], f["total"]) for f in after["families"]} == {("bands", 4), ("orbit", 2), ("crew", 2)}
    _, lib, number = fern["keys"][0].split(":")
    assert band.client.patch(f"/v1/libraries/{lib}/persons/{number}", json={"name": "Sorrel"}).status_code == 200
    assert {"Sorrel"} == {e["name"] for e in band.get("overview")["entries"]} - {"Nettle", "Jasper", "Moss"}


def test_the_reasons_of_the_page_are_the_ones_a_move_would_act_on(band):
    """Ready is what goes home, and nothing in it is refused by the plan."""
    seen = band.get("person/places", person="n:nettle")["why"]
    ready = [int(i) for i, reason in seen.items() if reason == person_page.READY]
    registry = band.client.app.state.registry
    moves, about = person_page.plan(registry, ready, str(band.root / "orbit" / "Nettle"))
    assert len(moves) == len(ready) == 1 and about["group"] == 0


def test_a_person_is_found_by_name_or_number_across_links(band):
    nettle = who.find("n:nettle")
    assert nettle.name == "Nettle" and nettle.key == "nettle"
    assert who.find(f"p:{band.lib_id}:{nettle.persons[0]}").persons == nettle.persons
    assert who.find("n:nobody") is None and who.find("p:x:none") is None
    snap = people_hub.snapshot(band.client.app.state.registry, _layout(band))
    assert person_faces._persons(snap.find("n:nettle")) == nettle.persons
    # The sidebar knows people by their number in one folder, whoever they were joined with.
    assert all(snap.find(f"p:{band.lib_id}:{n}") is snap.find("n: Nettle") for n in nettle.persons)


def test_the_command_line_shows_and_moves_the_same(band, capsys):
    from mediamind.cli import main

    def run(*args) -> dict:
        assert main(["people", *args, "--json"]) == 0
        return json.loads(capsys.readouterr().out.strip().splitlines()[-1])

    assert run("show", "Nettle") | {"own_folder": ""} == {
        "person": "Nettle", "own_folder": "", "files": 5, "folders": 2, "home": 3, "ready": 1, "group": 1}
    assert run("faces", "nettle")["examples"] == 5
    assert run("move", "Nettle")["to_move"] == 1 and (band.root / "inbox/alone.png").exists()
    assert run("move", "Nettle", "--yes")["moved"] == 1 and not (band.root / "inbox/alone.png").exists()
    run("home", "Nettle", "--none")
    assert run("home", "Nettle")["home"] is None
    assert Path(run("home", "Nettle", "--to", str(band.root / "inbox"))["home"]).name == "inbox"


def _layout(band):
    from mediamind.api.routes.people_view import people_layout

    return people_layout(band.client.app.state)


def test_their_page_asks_only_what_is_still_open(band):
    """One question a file, none about a face that has a name, none once they are in the file."""
    with closing(open_library_db(band.root)) as conn:
        band.add(conn, "inbox/twice.png", 40, (_like(NETTLE, 0.45, 40), None), (_like(NETTLE, 0.44, 41), None))
        nettle = conn.execute("SELECT id FROM persons WHERE name = 'Nettle'").fetchone()[0]
        for face in (band.faces["inbox/twice.png", 0], band.faces["inbox/twice.png", 1], band.faces["orbit/Jasper/b.png", 0]):
            insert(conn, "INSERT INTO pending_matches (face_id, person_id, confidence) VALUES (?, ?, 0.35)", (face, nettle))
        conn.commit()
    people_hub.forget()
    question, = band.get("person/faces", person="n:nettle")["questions"]
    assert [n["questions"] for n in band.get("insights")["people"].values() if n["questions"]] == [1]
    band.done(band.post("person/answer", person="n:nettle", faces=question["ids"], say="yes")["job"])
    assert band.get("person/faces", person="n:nettle")["questions"] == []


def test_counts_follow_whatever_was_done_with_a_face_without_a_new_snapshot(band, monkeypatch):
    """The page asks right after an answer: named, removed as no face, or left alone, the file's reason
    is the one it has now, though the slow list of files is still the old one."""
    with closing(open_library_db(band.root)) as conn:
        for i in range(3):  # the same unnamed face in three pictures: someone to ask about
            band.add(conn, f"inbox/stranger{i}.png", 40 + i, (_like(NETTLE, 0.7, 16 + i), "Nettle"), (_like(AXES[41], 0.8, 45 + i), None))
        conn.commit()
    people_hub.forget()
    ids = [str(band.files[f"inbox/stranger{i}.png"]) for i in range(2)]
    assert [band.get("person/places", person="n:nettle")["why"][i] for i in ids] == ["check", "check"]

    monkeypatch.setattr(people_hub, "_build", lambda *a, **k: pytest.fail("the counts waited for a new snapshot"))
    lib = f"/v1/libraries/{band.lib_id}"
    assert band.client.post(f"{lib}/faces/reject", json={"face_ids": [band.faces["inbox/stranger0.png", 1]]}).status_code == 200
    assert band.client.post(f"{lib}/teach/examples", json={"face_ids": [band.faces["inbox/stranger1.png", 1]], "name": "Jasper"}).status_code == 200
    seen = band.get("person/places", person="n:nettle", kept=True)
    assert [seen["why"][i] for i in ids] == ["ready", "group"]
    # Pictures already in one of their folders can still go to another.
    assert int(ids[1]) in next(g["files"] for g in seen["groups"] if g["names"] == ["Jasper", "Nettle"])


def test_a_second_move_waits_in_line_and_looks_at_the_files_again(band):
    """Asked for while the first is still moving: taken, not refused, and it finds the files where
    the first one put them."""
    jm = band.client.app.state.job_manager
    ids = [band.files["inbox/alone.png"], band.files["inbox/both.png"]]
    jasper = str(band.root / "orbit" / "Jasper")
    with jm.mark_busy(band.lib_id, "people-move"):
        home = band.post("person/move", 202, person="n:nettle", files=ids)
        there = band.post("person/move", 202, person="n:nettle", files=ids[1:], to=jasper)
        assert (home["phase"], there["phase"]) == ("waiting", "waiting")
    assert band.done(home)["moved"] == 2 and band.done(there)["moved"] == 1
    assert (band.root / "orbit/Nettle/alone.png").exists() and (band.root / "orbit/Jasper/both.png").exists()
