"""Suggestions (GET /v1/notices): what still waits in each folder, worked out again on every read
from the pages that do the work, so an entry goes away by itself once that page has nothing left.

The maintainer, 2026-12-14: "the suggestions is persisting things, but it is not checking if it is
resolved or not ... it tells me to go to one of the person's ... who's who page. There is something
pending there, but I went to that who's who page and everything is sorted." The old page kept
records (copies found, files filed, questions asked when a file arrived) that nothing checked
against the folder again. Each entry here is counted from what Who's who and Duplicates show."""

import sqlite3
import time

from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.api.routes import notices
from mediamind.core import placement
from mediamind.store.db import open_library_db
from conftest import insert
from test_loose_here import _setup as _bands


def _setup(tmp_path, monkeypatch, client):
    """Suggestions are about watched folders, so BANDS is one."""
    lib, bands = _bands(tmp_path, monkeypatch, client)
    client.app.state.registry.set_watched(lib, True, True)
    return lib, bands


def _entries(client):
    return {e["key"]: e for e in client.get("/v1/notices").json()["entries"]}


def test_each_entry_says_what_who_s_who_shows(tmp_path, monkeypatch):
    with TestClient(create_app()) as client:
        lib, bands = _setup(tmp_path, monkeypatch, client)
        got = _entries(client)
        assert set(got) == {f"person:{lib}:kestrel", f"person:{lib}:willow", f"groups:{lib}"}
        ready = {p["name"]: p for p in client.get(f"/v1/libraries/{lib}/inbox/ready").json()["people"]}
        for name in ("Kestrel", "Willow"):
            e, p = got[f"person:{lib}:{name.casefold()}"], ready[name]
            assert (e["ready"], e["check"], e["other"], e["confirm"]) == (
                p["ready"], len(p["check"]), len(p["other"]), len(p["confirm"]))
            assert e["person_id"] == p["person_id"] and e["library_name"] == "BANDS"
        assert got[f"person:{lib}:kestrel"]["sample_paths"][0] == str(bands / "PRISM" / "kestrel.jpg")
        groups = client.get(f"/v1/libraries/{lib}/teach/groups").json()
        assert got[f"groups:{lib}"]["count"] == len(groups) == 2
        # Yucca has no folder of her own: nothing to do about her files, so no entry.
        assert f"person:{lib}:yucca" not in got


def test_files_handled_outside_the_app_end_their_entries(tmp_path, monkeypatch):
    """Moved or deleted in Explorer: the next read drops them, as Who's who does when it opens."""
    with TestClient(create_app()) as client:
        lib, bands = _setup(tmp_path, monkeypatch, client)
        assert _entries(client)
        for name in ("kestrel", "willow", "kestrel_and_stranger", "kestrel_yucca", "yucca_zinnia"):
            (bands / "PRISM" / f"{name}.jpg").unlink()
        notices.forget_all()
        assert _entries(client) == {}


def test_an_answer_in_the_app_ends_the_entry_at_the_next_read(tmp_path, monkeypatch):
    """A write to the folder makes the next read count again, without waiting FRESH_SECONDS."""
    with TestClient(create_app()) as client:
        lib, bands = _setup(tmp_path, monkeypatch, client)
        assert f"groups:{lib}" in _entries(client)
        res = client.post(f"/v1/libraries/{lib}/files/forget-missing")  # any write to the folder
        assert res.status_code == 200
        assert notices._last[lib][0] == float("-inf")
        for name in ("kestrel_yucca", "yucca_zinnia"):
            (bands / "PRISM" / f"{name}.jpg").unlink()
        placement.forget_named_files()
        notices.forget(lib)
        assert f"groups:{lib}" not in _entries(client)


def test_duplicates_count_only_sets_still_on_disk(tmp_path, monkeypatch):
    with TestClient(create_app()) as client:
        lib, bands = _setup(tmp_path, monkeypatch, client)
        conn = open_library_db(bands)
        insert(conn, "INSERT INTO scans (id, type, state, started_at) VALUES ('s1', 'dedupe', 'succeeded', ?)",
               (time.time(),))
        for gid, members in ((1, (None, None)), (2, (None, "trashed")), (3, (None, None))):
            insert(conn, "INSERT INTO duplicate_groups (id, scan_id, match) VALUES (?, 's1', 'exact')", (gid,))
            for n, res in enumerate(members):
                path = f"d{gid}_{n}.jpg"
                (bands / path).write_bytes(b"x")
                insert(conn, "INSERT INTO duplicate_members (group_id, path, resolution) VALUES (?, ?, ?)",
                       (gid, path, res))
        conn.commit()
        conn.close()
        notices.forget(lib)
        dup = _entries(client)[f"duplicates:{lib}"]
        assert dup["count"] == 2  # set 2 is down to one file
        assert dup["sample_paths"] == [str(bands / "d1_0.jpg"), str(bands / "d3_0.jpg")]
        (bands / "d3_1.jpg").unlink()  # one copy deleted in Explorer: set 3 is over
        notices.forget(lib)
        assert _entries(client)[f"duplicates:{lib}"]["count"] == 1
        (bands / "d1_1.jpg").unlink()
        notices.forget(lib)
        assert f"duplicates:{lib}" not in _entries(client)


def test_a_folder_that_cant_be_reached_has_no_entries(tmp_path, monkeypatch):
    with TestClient(create_app()) as client:
        _setup(tmp_path, monkeypatch, client)
        monkeypatch.setattr(notices, "is_root_reachable", lambda root: False)
        monkeypatch.setattr(notices, "reachable_now", lambda root: False)
        notices.forget_all()
        body = client.get("/v1/notices").json()
        assert body["entries"] == [] and body["unreachable"] == 1


def test_a_read_that_overlaps_a_write_is_read_again(tmp_path, monkeypatch):
    with TestClient(create_app()) as client:
        lib, _ = _setup(tmp_path, monkeypatch, client)
        real = notices.folder_part

        def during(lib_):
            part = real(lib_)
            notices.forget(lib_.id)  # a write lands while this read runs
            return part

        monkeypatch.setattr(notices, "folder_part", during)
        client.get("/v1/notices")
        assert notices._last[lib][0] == float("-inf")


def test_a_folder_that_could_not_be_read_is_not_reported_as_done(tmp_path, monkeypatch):
    with TestClient(create_app()) as client:
        lib, _ = _setup(tmp_path, monkeypatch, client)
        read = notices.folder_part

        def busy(_lib):
            monkeypatch.setattr(notices, "folder_part", read)
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(notices, "folder_part", busy)
        first = client.get("/v1/notices").json()
        assert first["entries"] == [] and first["still_reading"] == 1  # the app asks again
        second = client.get("/v1/notices").json()
        assert second["still_reading"] == 0
        assert f"person:{lib}:kestrel" in {e["key"] for e in second["entries"]}


def _folder(client, lib):
    return next(f for f in client.get("/v1/notices").json()["folders"] if f["library_id"] == lib)


def test_a_folder_s_headings_match_who_s_who(tmp_path, monkeypatch):
    with TestClient(create_app()) as client:
        lib, _ = _setup(tmp_path, monkeypatch, client)
        body, folder = client.get("/v1/notices").json(), _folder(client, lib)
        people = [e for e in body["entries"] if e["kind"] == "person"]
        assert folder["ready_files"] == sum(e["ready"] for e in people) + folder["groups_ready"] > 0
        ready = {p["name"]: p for p in client.get(f"/v1/libraries/{lib}/inbox/ready").json()["people"]}
        assert {e["name"]: (e["folder"], e["leaving"]) for e in people} == {
            n: (ready[n]["folder"], ready[n]["leaving"]) for n in ("Kestrel", "Willow")}
        groups = next(e for e in body["entries"] if e["kind"] == "groups")
        assert sorted(tuple(s["names"]) for s in groups["sets"]) == [("Kestrel", "Yucca"), ("Yucca", "Zinnia")]
        assert sum(s["count"] for s in groups["sets"]) == groups["count"]


def test_a_picture_asked_about_twice_is_one_picture_to_look_at(tmp_path, monkeypatch):
    with TestClient(create_app()) as client:
        lib, bands = _setup(tmp_path, monkeypatch, client)
        both = "PRISM/kestrel.jpg"
        person = {"person_id": 1, "name": "Kestrel", "ready": 0, "ready_sample": [], "folder": None, "leaving": False,
                  "check": [{"path": both}], "other": [{"path": "PRISM/willow.jpg"}], "confirm": []}
        monkeypatch.setattr(notices.folder_inbox, "ready_for", lambda _lib: {"people": [person], "groups_ready": []})
        monkeypatch.setattr(notices, "pending_matches",
                            lambda root, arrived: [type("Q", (), {"abs_path": str(bands / both)})()])
        notices.forget(lib)
        assert _folder(client, lib)["face_files"] == 2


def test_duplicates_are_split_as_their_page_splits_them(tmp_path, monkeypatch):
    with TestClient(create_app()) as client:
        lib, bands = _setup(tmp_path, monkeypatch, client)
        conn = open_library_db(bands)
        insert(conn, "INSERT INTO scans (id, type, state, started_at) VALUES ('s1', 'dedupe', 'succeeded', ?)",
               (time.time(),))
        for gid, match in ((1, "exact"), (2, "near"), (3, "longer")):
            insert(conn, "INSERT INTO duplicate_groups (id, scan_id, match) VALUES (?, 's1', ?)", (gid, match))
            for n in range(2):
                (bands / f"d{gid}_{n}.jpg").write_bytes(b"x")
                insert(conn, "INSERT INTO duplicate_members (group_id, path, size) VALUES (?, ?, 10)", (gid, f"d{gid}_{n}.jpg"))
        conn.commit()
        conn.close()
        notices.forget(lib)
        dup = _entries(client)[f"duplicates:{lib}"]
        assert (dup["exact"]["sets"], dup["exact"]["files"], dup["exact"]["bytes"], dup["exact"]["first"]) == (1, 1, 10, 1)
        assert (dup["lookalike"]["sets"], dup["lookalike"]["first"]) == (2, 2)
        assert dup["lookalike"]["sample_paths"][0] == str(bands / "d2_0.jpg")
