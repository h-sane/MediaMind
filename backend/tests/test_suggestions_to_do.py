"""Suggestions' to-do list (core/to_do.py): a line for every folder that still has files to move,
files to check or duplicate sets waiting, with what its button opens; the line goes away by
itself once that work is done.

The maintainer, 2026-12-14: Suggestions is his notice board. While he is away it should keep
saying which folders still have work in them ("files in this folder still need moving to
someone's folder", "new duplicates here to check"), take him straight to that folder's page in a
new tab, and drop the line only when nothing is left there."""

import time

from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.api.routes import suggestions
from mediamind.core import placement, to_do
from mediamind.store import global_people as gp_store
from mediamind.store.db import open_library_db
from conftest import insert
from test_loose_here import _setup


def _lines(client):
    return [(e["under"], e["to_move"], e["to_check"], e["duplicates"])
            for e in client.get("/v1/suggestions").json()["to_do"]]


def test_one_read_says_the_same_as_each_folder_on_its_own(tmp_path, monkeypatch):
    with TestClient(create_app()) as client:
        lib, bands = _setup(tmp_path, monkeypatch, client)
        conn = open_library_db(bands)
        gp = gp_store.open_global_db()
        try:
            every = placement.loose_by_folder(gp, conn, lib, bands)
            assert set(every) == {"PRISM", "PRISM/KESTREL", "PRISM/sub"}
            for under, part in every.items():
                assert part == placement.here_breakdown(gp, conn, lib, bands, under)
        finally:
            gp.close()
            conn.close()


def test_a_folder_with_work_left_gets_a_line_and_loses_it_when_done(tmp_path, monkeypatch):
    with TestClient(create_app()) as client:
        lib, bands = _setup(tmp_path, monkeypatch, client)
        [line] = client.get("/v1/suggestions").json()["to_do"]
        # Kestrel alone, Kestrel with a stranger seen only there, and Willow alone are ready to move (into
        # KESTREL, and Willow's own folder outside PRISM); Kestrel with Yucca, and Yucca with Zinnia wait.
        # KESTREL holds only Kestrel's own picture and sub only Yucca's (no folder): no lines.
        assert line == {"library_id": lib, "library_name": "BANDS", "under": "PRISM", "name": "PRISM",
                        "path": str(bands / "PRISM"), "to_move": 3, "to_check": 2, "duplicates": 0}

        # All of them are dealt with (moved, answered): nothing left, so the line goes.
        conn = open_library_db(bands)
        gone = [r["id"] for r in conn.execute(
            "SELECT id FROM files WHERE path IN ('PRISM/kestrel.jpg', 'PRISM/willow.jpg', "
            "'PRISM/kestrel_and_stranger.jpg', 'PRISM/kestrel_yucca.jpg', 'PRISM/yucca_zinnia.jpg')")]
        conn.executemany("DELETE FROM main.faces WHERE file_id = ?", [(i,) for i in gone])
        conn.executemany("DELETE FROM main.files WHERE id = ?", [(i,) for i in gone])
        conn.commit()
        conn.close()
        placement.forget_named_files()
        suggestions.forget(lib)
        assert _lines(client) == []


def test_waiting_duplicate_sets_put_the_folder_on_the_list(tmp_path, monkeypatch):
    with TestClient(create_app()) as client:
        lib, bands = _setup(tmp_path, monkeypatch, client)
        conn = open_library_db(bands)
        insert(conn, "INSERT INTO scans (id, type, state, started_at) VALUES ('s1', 'dedupe', 'succeeded', ?)",
               (time.time(),))
        for gid, members in ((1, (None, None)), (2, (None, "trashed")), (3, (None, "keep", None))):
            insert(conn, "INSERT INTO duplicate_groups (id, scan_id, match) VALUES (?, 's1', 'exact')", (gid,))
            for n, res in enumerate(members):
                insert(conn, "INSERT INTO duplicate_members (group_id, path, resolution) VALUES (?, ?, ?)",
                       (gid, f"d{gid}_{n}.jpg", res))
        conn.commit()
        # Set 2 is down to one file; sets 1 and 3 still wait.
        assert to_do.duplicate_sets(conn) == 2
        conn.execute("UPDATE main.duplicate_groups SET ignored_at = ? WHERE id = 3", (time.time(),))
        conn.commit()
        assert to_do.duplicate_sets(conn) == 1
        conn.close()
        suggestions.forget(lib)
        lines = _lines(client)
        # The folder's own line carries them: the Duplicates page is the folder's, not PRISM's.
        assert ("", 0, 0, 1) in lines and ("PRISM", 3, 2, 0) in lines


def test_a_folder_that_cant_be_reached_is_left_out(tmp_path, monkeypatch):
    with TestClient(create_app()) as client:
        lib, _ = _setup(tmp_path, monkeypatch, client)
        monkeypatch.setattr(suggestions, "is_root_reachable", lambda root: False)
        suggestions.forget(lib)
        assert client.get("/v1/suggestions").json()["to_do"] == []


def test_a_guests_files_waiting_for_a_confirm_count_as_to_check(tmp_path, monkeypatch):
    """The group folder case: files of someone from another group lie loose in a group folder. Until the
    user confirms them they are "to check"; the folder's line says so and opens its Who's who."""
    from test_guest_moves import _setup as _guests

    with TestClient(create_app()) as client:
        lib, prism, _, _ = _guests(tmp_path, monkeypatch, client)
        conn = open_library_db(prism)
        gp = gp_store.open_global_db()
        try:
            here = placement.here_breakdown(gp, conn, lib, prism, "")
            assert placement.loose_by_folder(gp, conn, lib, prism)[""] == here
        finally:
            gp.close()
            conn.close()
        assert here["confirm"] >= 2
        [line] = client.get("/v1/suggestions").json()["to_do"]
        assert line["under"] == "" and line["to_check"] >= here["confirm"]
        assert line["to_move"] == here["ready"] + here["ready_elsewhere"]
