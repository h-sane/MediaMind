"""The Suggestions page's engine side: one read for everything, and the answers it added (keep the
new copy, remove many copies, one wrong face out of a group, one filed picture back, "someone
else" by name)."""

import threading
import time
from pathlib import Path

from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.api.routes import suggestions
from mediamind.core import arrivals
from mediamind.core.faces import teach
from mediamind.store.db import open_library_db
from test_arrivals import (KESTREL, P, STRANGER, WILLOW, _arrive, _face, _index, _job, _bands_with_kestrel, _near,
                           _picture, _pm, _register)
from conftest import insert


def _exact_copies(client, tmp_path, names):
    """orig.png in A, and arrived exact copies of it in B: their inbox ids."""
    a, b = tmp_path / "A", tmp_path / "B"
    _register(client, a)
    b_id = _register(client, b)
    conn = open_library_db(a)
    _index(conn, a, _picture(a / "orig.png", 5))
    conn.close()
    for name in names:
        (b / name).write_bytes((a / "orig.png").read_bytes())
        conn = open_library_db(b)
        _index(conn, b, b / name)
        conn.close()
        arrivals.run_batch(client.app.state.registry, b_id, [str(b / name)], P)
    # Every copy is paired with every other one; these are the pairs with the original.
    copies = client.get("/v1/inbox").json()["copies"]
    ids = [next(c["id"] for c in copies if (c["path"], c["other_path"]) == (str(b / name), str(a / "orig.png")))
           for name in names]
    return a, b, ids


def test_remove_the_copy_already_there_keeps_the_new_one(tmp_path, monkeypatch):
    trashed = []
    monkeypatch.setattr("send2trash.send2trash", lambda p: trashed.append(p))
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        a, b, [c1, c2] = _exact_copies(client, tmp_path, ["c1.png", "c2.png"])

        # The new one changed: removing the old one could lose the last copy. Nothing goes.
        (b / "c2.png").write_bytes(b"changed since")
        r = client.post(f"/v1/inbox/copies/{c2}/remove-other")
        assert r.status_code == 409 and trashed == []

        assert client.post(f"/v1/inbox/copies/{c1}/remove-other").json() == {"status": "ok"}
        assert trashed == [str(a / "orig.png")]
        assert [(c["path"], c["other_path"]) for c in client.get("/v1/inbox").json()["copies"]] == \
            [(str(b / "c2.png"), str(b / "c1.png"))]  # the two new ones are still copies of each other

        # The one already there went away meanwhile: nothing to remove.
        _, _, [c3] = _exact_copies(client, tmp_path / "again", ["c3.png"])
        other = next(c["other_path"] for c in client.get("/v1/inbox").json()["copies"] if c["id"] == c3)
        Path(other).unlink()
        assert client.post(f"/v1/inbox/copies/{c3}/remove-other").status_code == 409


def test_a_copy_on_a_drive_that_doesnt_answer_is_named_as_unreadable_not_changed(tmp_path, monkeypatch):
    """2026-12-05: the copy already there sat on a vault kept busy by a scan; the refusal said the
    files "changed or are gone", which they had not. Still nothing is removed, and it says why."""
    from mediamind.api.routes import inbox

    trashed = []
    monkeypatch.setattr("send2trash.send2trash", lambda p: trashed.append(p))
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        a, b, [c1] = _exact_copies(client, tmp_path, ["c1.png"])
        real_hash = inbox.hash_file

        def busy_drive(path):
            if Path(path) == a / "orig.png":
                raise OSError(22, "Invalid argument")
            return real_hash(path)

        monkeypatch.setattr(inbox, "hash_file", busy_drive)
        for side in ("remove", "remove-other"):
            r = client.post(f"/v1/inbox/copies/{c1}/{side}")
            assert r.status_code == 409 and trashed == []
            assert r.json()["detail"].startswith("The copy already there couldn't be read right now")

        (b / "c1.png").write_bytes(b"changed since")
        assert client.post(f"/v1/inbox/copies/{c1}/remove").json()["detail"] == \
            "The copy that arrived changed. Nothing was removed."


def test_remove_many_copies_skips_a_changed_one_and_says_why(tmp_path, monkeypatch):
    trashed = []
    monkeypatch.setattr("send2trash.send2trash", lambda p: (trashed.append(p), Path(p).unlink()))
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        _, b, ids = _exact_copies(client, tmp_path, ["c1.png", "c2.png", "c3.png"])
        (b / "c2.png").write_bytes(b"changed since")
        res = client.post("/v1/inbox/copies/remove", json={"ids": ids}).json()
        job = _job(client, res["job_id"])
        assert job.state == "succeeded"
        assert job.result["removed"] == 2 and [s["id"] for s in job.result["skipped"]] == [ids[1]]
        assert sorted(trashed) == [str(b / "c1.png"), str(b / "c3.png")]
        assert (tmp_path / "A" / "orig.png").exists() and (b / "c2.png").exists()
        assert [i for i in ids if i in {c["id"] for c in client.get("/v1/inbox").json()["copies"]}] == [ids[1]]


def test_a_wrong_face_dropped_from_a_group_is_left_out_when_the_rest_is_named(tmp_path):
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        downloads = tmp_path / "Downloads"
        d_id = _register(client, downloads)
        _arrive(client, downloads, d_id, [(f"s{i}.png", [_near(STRANGER)]) for i in range(4)])
        [group] = client.get("/v1/inbox").json()["unknown_groups"]
        wrong = group["faces"][0]

        assert client.post(f"/v1/inbox/unknown-groups/{group['id']}/drop", json=wrong).json() == {"status": "ok"}
        assert client.post(f"/v1/inbox/unknown-groups/{group['id']}/drop", json=wrong).status_code == 404
        [left] = client.get("/v1/inbox").json()["unknown_groups"]
        assert left["file_count"] == 3 and wrong["face_id"] not in {f["face_id"] for f in left["faces"]}

        # Another batch doesn't bring it back into the group.
        _arrive(client, downloads, d_id, [("s9.png", [_near(STRANGER)])])
        assert wrong["face_id"] not in {f["face_id"] for f in client.get("/v1/inbox").json()["unknown_groups"][0]["faces"]}

        res = client.post(f"/v1/inbox/unknown-groups/{group['id']}/name", json={"name": "Garnet"}).json()
        assert _job(client, res["job_id"]).state == "succeeded"
        conn = open_library_db(downloads)
        person = conn.execute("SELECT p.name FROM faces f LEFT JOIN persons p ON p.id = f.person_id WHERE f.id = ?",
                              (wrong["face_id"],)).fetchone()
        conn.close()
        assert person["name"] != "Garnet"


def test_someone_else_by_name_makes_that_person_here_and_says_no_to_the_suggested_one(tmp_path):
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        root = tmp_path / "Lib"
        lib_id = _register(client, root)
        conn = open_library_db(root)
        kestrel = teach.add_examples(conn, [_face(conn, _index(conn, root, _picture(root / "k.png", 1)), _near(KESTREL))],
                                    name="Kestrel")
        face = _face(conn, _index(conn, root, _picture(root / "w.png", 2)), _near(WILLOW))
        pid = insert(conn, "INSERT INTO pending_matches (face_id, person_id, confidence) VALUES (?, ?, 0.6)",
                           (face, kestrel)).lastrowid
        conn.commit()
        conn.close()

        body = {"decisions": [{"pending_id": pid, "decision": "confirmed", "reassign_to_name": "  willow ",
                               "face_id": face, "person_id": kestrel}]}
        assert client.post(f"/v1/libraries/{lib_id}/pending/decisions", json=body).json() == {"updated": 1}
        conn = open_library_db(root)
        row = conn.execute("SELECT p.name FROM faces f JOIN persons p ON p.id = f.person_id WHERE f.id = ?",
                           (face,)).fetchone()
        rejected = conn.execute("SELECT COUNT(*) FROM rejected_matches WHERE person_id = ?", (kestrel,)).fetchone()[0]
        conn.close()
        assert row["name"] == "willow" and rejected == 1


def test_one_filed_picture_goes_back_and_the_batch_stays_until_its_last(tmp_path):
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        bands, _ = _bands_with_kestrel(client, tmp_path)
        downloads = tmp_path / "Downloads"
        d_id = _register(client, downloads)
        client.put(f"/v1/libraries/{d_id}/auto-file", json={"enabled": True})
        res = _arrive(client, downloads, d_id, [("n1.png", [_near(KESTREL)]), ("n2.png", [_near(KESTREL)])])
        assert res["filed"] == 2
        [filed] = client.get("/v1/suggestions").json()["filed"]
        assert len(filed["sample_paths"]) == 2

        one = client.post(f"/v1/inbox/filed/{filed['id']}/undo-one", json={"path": str(bands / "KESTREL" / "n1.png")})
        assert one.json() == {"status": "ok", "last": False}
        assert (downloads / "n1.png").exists() and (bands / "KESTREL" / "n2.png").exists()
        [filed] = client.get("/v1/suggestions").json()["filed"]
        assert filed["sample_paths"] == [str(bands / "KESTREL" / "n2.png")]

        last = client.post(f"/v1/inbox/filed/{filed['id']}/undo-one", json={"path": str(bands / "KESTREL" / "n2.png")})
        assert last.json()["last"] is True
        assert client.get("/v1/suggestions").json()["filed"] == []


def test_suggestions_reads_every_folder_once_and_survives_one_that_fails(tmp_path, monkeypatch):
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        good, bad = tmp_path / "Good", tmp_path / "Bad"
        good_id = _register(client, good)
        _register(client, bad)
        conn = open_library_db(good)
        kestrel = teach.add_examples(conn, [_face(conn, _index(conn, good, _picture(good / "k.png", 1)), _near(KESTREL))],
                                    name="Kestrel")
        face = _face(conn, _index(conn, good, _picture(good / "q.png", 3)), _near(WILLOW))
        insert(conn, "INSERT INTO pending_matches (face_id, person_id, confidence) VALUES (?, ?, 0.6)", (face, kestrel))
        insert(conn, "INSERT INTO watch_arrivals (path, arrived_at) VALUES ('q.png', strftime('%s','now'))")
        conn.commit()
        conn.close()

        real = suggestions._library_part

        def flaky(lib):
            if lib.name == "Bad":
                raise OSError("the drive went away")
            return real(lib)

        monkeypatch.setattr(suggestions, "_library_part", flaky)
        monkeypatch.setattr(suggestions, "reads_unified", lambda: False)  # read both, waiting or not
        body = client.get("/v1/suggestions").json()
        assert body["unreachable"] == 1
        [q] = body["pending"]
        assert q["library_id"] == good_id and q["person_name"] == "Kestrel" and q["abs_path"] == str(good / "q.png")


def test_a_slow_folder_never_holds_the_page_and_shows_its_last_read(tmp_path, monkeypatch):
    monkeypatch.setattr(suggestions, "WAIT_SECONDS", 0.3)
    gate = threading.Event()
    real = suggestions._library_part

    def slow(lib):
        if lib.name == "Slow":
            gate.wait(10)
        return real(lib)

    monkeypatch.setattr(suggestions, "_library_part", slow)
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        root = tmp_path / "Slow"
        lib_id = _register(client, root)
        conn = open_library_db(root)
        kestrel = teach.add_examples(conn, [_face(conn, _index(conn, root, _picture(root / "k.png", 1)), _near(KESTREL))],
                                    name="Kestrel")
        face = _face(conn, _index(conn, root, _picture(root / "q.png", 3)), _near(WILLOW))
        insert(conn, "INSERT INTO pending_matches (face_id, person_id, confidence) VALUES (?, ?, 0.6)", (face, kestrel))
        insert(conn, "INSERT INTO watch_arrivals (path, arrived_at) VALUES ('q.png', strftime('%s','now'))")
        conn.commit()
        conn.close()

        started = time.monotonic()
        body = client.get("/v1/suggestions").json()
        assert time.monotonic() - started < 3
        assert body["still_reading"] == 1 and body["pending"] == []

        gate.set()
        suggestions._running[lib_id].result(timeout=10)
        assert len(client.get("/v1/suggestions").json()["pending"]) == 1

        gate.clear()  # slow again: the page shows what the last read found
        body = client.get("/v1/suggestions").json()
        assert body["still_reading"] == 1 and len(body["pending"]) == 1
        gate.set()


def test_delete_both_removes_the_two_files_and_refuses_when_one_changed(tmp_path, monkeypatch):
    trashed = []
    monkeypatch.setattr("send2trash.send2trash", lambda p: trashed.append(p))
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        a, b, [c1, c2, c3] = _exact_copies(client, tmp_path, ["c1.png", "c2.png", "c3.png"])
        assert client.post(f"/v1/inbox/copies/{c1}/remove-both").json() == {"status": "ok"}
        assert sorted(trashed) == sorted([str(b / "c1.png"), str(a / "orig.png")])

        trashed.clear()
        (b / "c3.png").write_bytes(b"changed since")
        res = client.post("/v1/inbox/copies/remove", json={"ids": [c2, c3], "side": "both"}).json()
        job = _job(client, res["job_id"])
        assert job.result["removed"] == 1 and [s["id"] for s in job.result["skipped"]] == [c3]
        assert str(b / "c3.png") not in trashed
        assert client.post("/v1/inbox/copies/remove", json={"ids": [c3], "side": "all"}).status_code == 422
