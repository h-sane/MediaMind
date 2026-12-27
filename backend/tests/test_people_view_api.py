"""People view API end to end over real per-library DBs: separately scanned
sibling folders group under their shared parent, and pins/collections work
through HTTP."""

from __future__ import annotations

import time
from contextlib import closing
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mediamind.api.app import create_app

from mediamind.store.db import open_library_db
from mediamind.store.embeddings import CachedFace
from mediamind.store.persons import FileFaces, persist_face_scan, rename_person, upsert_file
from conftest import insert

PROVIDER = "fake-color"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    with TestClient(create_app()) as c:
        yield c


def _seed(library_root: Path, name: str | None) -> None:
    """One face scan with a single person, optionally named."""
    conn = open_library_db(library_root)
    fid = upsert_file(conn, "a.jpg", "photo", 100, 0.0, "h_a", True)
    conn.commit()
    ff = [
        FileFaces(
            file_id=fid,
            content_hash="h_a",
            decoded_ok=True,
            faces=[CachedFace(frame_no=0, bbox=(0, 0, 64, 64), embedding=np.array([1.0, 0.0, 0.0], dtype=np.float32))],
        )
    ]
    persist_face_scan(
        conn,
        scan_id="s1",
        provider_id=PROVIDER,
        file_faces=ff,
        labels=np.array([0], dtype=int),
        owners=[0],
        started_at=time.time() - 1,
        finished_at=time.time(),
        params={"provider_id": PROVIDER},
        summary={"files": 1, "faces": 1, "people": 1},
    )
    if name:
        pid = conn.execute("SELECT id FROM persons LIMIT 1").fetchone()["id"]
        rename_person(conn, pid, name)
    conn.close()


def _library(client, path: Path, name: str | None) -> str:
    path.mkdir(parents=True)
    _seed(path, name)
    res = client.post("/v1/libraries", json={"path": str(path)})
    assert res.status_code == 201
    return res.json()["id"]


def test_sibling_libraries_group_under_shared_parent_and_collections_move_people(client, tmp_path):
    _library(client, tmp_path / "bands" / "orbit", "Nettle")
    _library(client, tmp_path / "bands" / "ember", "Wren")

    body = client.get("/v1/people-view/overview").json()
    assert {e["name"] for e in body["entries"]} == {"Nettle", "Wren"}
    assert [n["name"] for n in body["tree"]] == ["bands"]
    assert [g["name"] for g in body["tree"][0]["subgroups"]] == ["ember", "orbit"]

    nettle = next(e for e in body["entries"] if e["name"] == "Nettle")
    coll = client.post("/v1/people-view/collections", json={"name": "Favourites"}).json()
    assert client.post(f"/v1/people-view/collections/{coll['id']}/members", json={"keys": nettle["keys"]}).status_code == 200
    client.post("/v1/people-view/pins", json={"key": nettle["keys"][0]})

    body = client.get("/v1/people-view/overview").json()
    assert [n["name"] for n in body["tree"]][:1] == ["Favourites"]
    assert body["tree"][0]["person_ids"] == [nettle["id"]]
    moved = next(e for e in body["entries"] if e["name"] == "Nettle")
    assert moved["collection_id"] == coll["id"] and moved["pinned"] is True
    assert body["pins"][0]["available"] is True and body["pins"][0]["label"] == "Nettle"

    client.post("/v1/people-view/collections/remove-members", json={"keys": nettle["keys"]})
    body = client.get("/v1/people-view/overview").json()
    assert next(e for e in body["entries"] if e["name"] == "Nettle")["collection_id"] is None


def test_unknown_collection_is_404_and_blank_name_is_422(client):
    assert client.post("/v1/people-view/collections/nope/members", json={"keys": ["p:a:1"]}).status_code == 404
    assert client.post("/v1/people-view/collections", json={"name": "  "}).status_code == 422


def test_hidden_person_leaves_the_overview_and_can_be_restored(client, tmp_path):
    _library(client, tmp_path / "a", "Nettle")
    _library(client, tmp_path / "b", "Wren")
    nettle = next(e for e in client.get("/v1/people-view/overview").json()["entries"] if e["name"] == "Nettle")

    client.post("/v1/people-view/pins", json={"key": nettle["keys"][0]})
    assert client.post("/v1/people-view/hide", json={"keys": nettle["keys"]}).status_code == 200
    body = client.get("/v1/people-view/overview").json()
    assert [e["name"] for e in body["entries"]] == ["Wren"]
    assert [e["name"] for e in body["hidden"]] == ["Nettle"]
    assert body["pins"] == []

    client.post("/v1/people-view/unhide", json={"keys": nettle["keys"]})
    body = client.get("/v1/people-view/overview").json()
    assert {e["name"] for e in body["entries"]} == {"Nettle", "Wren"} and body["hidden"] == []


def test_merge_links_an_unnamed_person_from_another_library_into_the_named_one(client, tmp_path):
    _library(client, tmp_path / "a", "Nettle")
    _library(client, tmp_path / "b", None)
    entries = client.get("/v1/people-view/overview").json()["entries"]
    target = next(e for e in entries if e["name"] == "Nettle")
    source = next(e for e in entries if e["name"] is None)

    res = client.post("/v1/people-view/merge", json={"source_keys": source["keys"], "target_keys": target["keys"]})
    assert res.status_code == 200
    merged = client.get("/v1/people-view/overview").json()["entries"]
    assert len(merged) == 1 and merged[0]["name"] == "Nettle" and len(merged[0]["members"]) == 2

    assert client.post("/v1/people-view/merge", json={"source_keys": target["keys"], "target_keys": target["keys"]}).status_code == 422


def _seed_two_faces(library_root: Path, bad_first: bool) -> None:
    """One person whose largest face lives in an undecodable file and whose smaller
    face is in a real image (or, with bad_first=False, both files undecodable)."""
    import cv2

    ok, buf = cv2.imencode(".jpg", np.full((64, 64, 3), 200, dtype=np.uint8))
    (library_root / "good.jpg").write_bytes(bytes(buf) if bad_first else b"not an image")
    (library_root / "bad.jpg").write_bytes(b"not an image")
    conn = open_library_db(library_root)
    ids = [upsert_file(conn, n, "photo", 100, 0.0, f"h_{n}", True) for n in ("bad.jpg", "good.jpg")]
    conn.commit()
    boxes = [(0, 0, 60, 60), (0, 0, 30, 30)]
    ff = [
        FileFaces(
            file_id=fid,
            content_hash=f"h{i}",
            decoded_ok=True,
            faces=[CachedFace(frame_no=0, bbox=box, embedding=np.array([1.0, 0.0, 0.0], dtype=np.float32))],
        )
        for i, (fid, box) in enumerate(zip(ids, boxes))
    ]
    persist_face_scan(
        conn, scan_id="s1", provider_id=PROVIDER, file_faces=ff, labels=np.array([0, 0], dtype=int),
        owners=[0, 1], started_at=time.time() - 1, finished_at=time.time(),
        params={"provider_id": PROVIDER}, summary={"files": 2, "faces": 2, "people": 1},
    )
    conn.close()


def _register(client, path: Path) -> str:
    res = client.post("/v1/libraries", json={"path": str(path)})
    assert res.status_code == 201
    return res.json()["id"]


def test_card_thumbnail_skips_an_undecodable_face_and_uses_the_next(client, tmp_path):
    root = tmp_path / "lib"
    root.mkdir()
    _seed_two_faces(root, bad_first=True)
    lib = _register(client, root)
    pid = client.get("/v1/people-view/overview").json()["entries"][0]["members"][0]["local_person_id"]

    res = client.get(f"/v1/people-view/persons/{lib}/{pid}/thumbnail")
    assert res.status_code == 200 and res.headers["content-type"] == "image/jpeg"
    assert len(client.get("/v1/people-view/overview").json()["entries"]) == 1


def test_person_with_no_croppable_face_is_dropped_from_the_view(client, tmp_path):
    root = tmp_path / "lib"
    root.mkdir()
    _seed_two_faces(root, bad_first=False)
    lib = _register(client, root)
    pid = client.get("/v1/people-view/overview").json()["entries"][0]["members"][0]["local_person_id"]

    assert client.get(f"/v1/people-view/persons/{lib}/{pid}/thumbnail").status_code == 410
    assert client.get("/v1/people-view/overview").json()["entries"] == []
    assert client.get("/v1/people-view/overview").json()["hidden"] == []


def test_missing_source_file_is_not_evidence_the_person_is_fake(client, tmp_path):
    lib = _library(client, tmp_path / "lib", "Nettle")  # a.jpg was never written to disk
    pid = client.get("/v1/people-view/overview").json()["entries"][0]["members"][0]["local_person_id"]

    assert client.get(f"/v1/people-view/persons/{lib}/{pid}/thumbnail").status_code == 404
    assert len(client.get("/v1/people-view/overview").json()["entries"]) == 1


def test_card_thumbnail_borrows_the_same_persons_face_from_another_folder(client, tmp_path):
    """A person known in this folder only by name (examples from elsewhere) shows their face
    from the folder that has it: a person is one set across every folder."""
    home = tmp_path / "home"
    home.mkdir()
    _seed_two_faces(home, bad_first=True)
    conn = open_library_db(home)
    rename_person(conn, conn.execute("SELECT id FROM persons LIMIT 1").fetchone()["id"], "Nettle")
    conn.close()
    _register(client, home)

    inbox = tmp_path / "inbox"
    inbox.mkdir()
    conn = open_library_db(inbox)
    pid = insert(conn, "INSERT INTO persons (auto_label, name, provider_id) VALUES ('Person_001', ' nettle ', ?)",
                       (PROVIDER,)).lastrowid
    conn.commit()
    conn.close()
    lib = _register(client, inbox)

    res = client.get(f"/v1/people-view/persons/{lib}/{pid}/thumbnail")
    assert res.status_code == 200 and res.headers["content-type"] == "image/jpeg"


def test_card_thumbnail_borrows_from_another_folder_when_local_files_are_gone(client, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    _seed_two_faces(home, bad_first=True)
    conn = open_library_db(home)
    rename_person(conn, conn.execute("SELECT id FROM persons LIMIT 1").fetchone()["id"], "Nettle")
    conn.close()
    _register(client, home)

    moved = tmp_path / "moved"
    moved.mkdir()
    _seed_two_faces(moved, bad_first=True)
    conn = open_library_db(moved)
    pid = conn.execute("SELECT id FROM persons LIMIT 1").fetchone()["id"]
    rename_person(conn, pid, "Nettle")
    conn.close()
    for name in ("good.jpg", "bad.jpg"):
        (moved / name).unlink()
    lib = _register(client, moved)

    assert client.get(f"/v1/people-view/persons/{lib}/{pid}/thumbnail").status_code == 200


def test_same_name_in_two_folders_is_one_person(client, tmp_path):
    for folder in ("a", "b"):
        root = tmp_path / folder
        root.mkdir()
        _seed_two_faces(root, bad_first=True)
        conn = open_library_db(root)
        rename_person(conn, conn.execute("SELECT id FROM persons LIMIT 1").fetchone()["id"], "Nettle" if folder == "a" else " nettle")
        conn.close()
        _register(client, root)

    entries = client.get("/v1/people-view/overview").json()["entries"]
    assert len(entries) == 1 and len(entries[0]["keys"]) == 2 and entries[0]["face_count"] == 4


def test_named_person_with_no_face_anywhere_is_not_dropped(client, tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    conn = open_library_db(inbox)
    pid = insert(conn, "INSERT INTO persons (auto_label, name, provider_id) VALUES ('Person_001', 'Nettle', ?)",
                       (PROVIDER,)).lastrowid
    conn.commit()
    conn.close()
    lib = _register(client, inbox)

    assert client.get(f"/v1/people-view/persons/{lib}/{pid}/thumbnail").status_code == 404


def test_verify_sweep_reports_and_drops_persons_with_no_croppable_face(client, tmp_path):
    root = tmp_path / "lib"
    root.mkdir()
    _seed_two_faces(root, bad_first=False)
    lib = _register(client, root)
    key = client.get("/v1/people-view/overview").json()["entries"][0]["keys"][0]

    res = client.post("/v1/people-view/verify", json={"keys": [key, "p:nope:1", "garbage"]})
    assert res.status_code == 200 and res.json() == {"unusable": [key]}
    assert client.get("/v1/people-view/overview").json()["entries"] == []


def test_unprocessed_files_are_listed_and_can_be_tagged_to_a_person(client, tmp_path):
    from mediamind.store.unprocessed import replace_unprocessed

    lib = _library(client, tmp_path / "lib", "Nettle")
    root = tmp_path / "lib"
    conn = open_library_db(root)
    replace_unprocessed(conn, [("sub/long.mp4", "video", 5_000_000_000, "read_timeout", "The drive did not deliver this file in time.")], "s9")
    pid = conn.execute("SELECT id FROM persons LIMIT 1").fetchone()["id"]
    conn.close()

    rows = client.get(f"/v1/libraries/{lib}/unprocessed").json()
    assert [(r["path"], r["reason"], r["person_ids"]) for r in rows] == [("sub/long.mp4", "read_timeout", [])]
    assert client.get(f"/v1/libraries/{lib}/unprocessed", params={"under": "sub"}).json()[0]["path"] == "sub/long.mp4"
    assert client.get(f"/v1/libraries/{lib}/unprocessed", params={"under": "other"}).json() == []

    assert client.post(f"/v1/libraries/{lib}/unprocessed/tag", json={"path": "sub/long.mp4", "person_id": pid}).status_code == 200
    assert client.get(f"/v1/libraries/{lib}/unprocessed").json()[0]["person_ids"] == [pid]
    media = client.get(f"/v1/libraries/{lib}/persons/{pid}/media").json()
    assert [m["path"] for m in media if m["via_manual"]] == ["sub/long.mp4"]

    assert client.post(f"/v1/libraries/{lib}/unprocessed/tag", json={"path": "x.mp4", "person_id": 9999}).status_code == 404
    several = {"path": "sub/long.mp4", "more_paths": ["sub/b.mp4", "sub/c.mp4"], "person_id": pid}
    assert client.post(f"/v1/libraries/{lib}/unprocessed/tag", json=several).status_code == 200
    with closing(open_library_db(root)) as conn:
        assert {r["path"] for r in conn.execute("SELECT path FROM manual_tags")} == {"sub/long.mp4", "sub/b.mp4", "sub/c.mp4"}
    client.post(f"/v1/libraries/{lib}/unprocessed/untag", json={"path": "sub/long.mp4", "person_id": pid})
    assert client.get(f"/v1/libraries/{lib}/unprocessed").json()[0]["person_ids"] == []
