"""Watched-folder arrivals (docs/WATCHDOG_PLAN.md D2-D6, §8): copies across folders, examples from
the global cache, the unknown-face pool, and the inbox API."""

import time
import zlib  # a stable picture seed per name; hash() changes every run
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from mediamind.api.app import create_app
from mediamind.core import arrivals, example_cache
from mediamind.core.faces import teach
from mediamind.core.hashing import hash_file
from mediamind.core.ingest import picture_hash, store_file_cache
from mediamind.core.scanner import ScannedFile
from mediamind.providers.catalog import CatalogEntry, LicenseInfo
from mediamind.providers.manager import ProviderManager
from mediamind.store import fingerprints
from mediamind.store import global_people as gp_store
from mediamind.store.db import open_library_db
from conftest import insert

P = "fake"
RESULT_KEYS = {"folder", "new", "filed", "filed_to", "questions", "copies", "exact_copies", "unknown_groups",
               "group_pictures", "needs_home", "misplaced", "duplicates", "copies_elsewhere", "ready", "ready_for",
               "no_faces"}


@pytest.fixture(autouse=True)
def _empty_fingerprint_buffer():
    fingerprints._buffer.clear()  # rows other tests hashed belong to their own app-data
    yield


def _pm(tmp_path):
    entry = CatalogEntry(id=P, name="Fake", description="Test only",
                         license=LicenseInfo(name="MIT", url="", commercial_use=True, summary=""),
                         downloads=[], archive="none", extract_subdir="", embedding_dim=64, cluster_eps=0.5, kind="fake")
    return ProviderManager(tmp_path / "models", catalog=[entry])


def _unit(v):
    return (v / np.linalg.norm(v)).astype(np.float32)


RNG = np.random.default_rng(7)
KESTREL, WILLOW, STRANGER, STRANGER2 = (_unit(RNG.normal(size=64)) for _ in range(4))


def _near(v):
    return _unit(v + RNG.normal(scale=0.03, size=64))


def _picture(path: Path, seed: int, fmt: str | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    noise = np.random.default_rng(seed).integers(0, 255, size=(64, 64, 3), dtype=np.uint8)
    Image.fromarray(noise).resize((256, 256), Image.NEAREST).save(path, format=fmt, quality=95)
    return path


def _index(conn, root: Path, path: Path, kind="image", content_hash=None) -> int:
    """What ingest does for one file: the files row through the single hash write point."""
    st = path.stat()
    h = content_hash or hash_file(path)
    return store_file_cache(conn, root, ScannedFile(path, kind, st.st_size, st.st_mtime), h,
                            picture_hash(path) if kind == "image" else None)


def _face(conn, file_id, emb, x=0, frame=0):
    return insert(conn, 
        "INSERT INTO faces (file_id, provider_id, frame_no, bbox_x1, bbox_y1, bbox_x2, bbox_y2, embedding)"
        " VALUES (?, ?, ?, ?, 0, ?, 100, ?)", (file_id, P, frame, x, x + 100, emb.tobytes())).lastrowid


def _register(client, path: Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    return client.post("/v1/libraries", json={"path": str(path)}).json()["id"]


def _job(client, job_id):
    jm = client.app.state.job_manager
    for _ in range(200):
        job = jm.get(job_id)
        if job.state in ("succeeded", "failed", "cancelled"):
            return job
        time.sleep(0.05)
    raise AssertionError(job)


def _bands_with_kestrel(client, tmp_path):
    """BANDS, with Kestrel named in it and her own folder BANDS/KESTREL."""
    bands = tmp_path / "BANDS"
    k_id = _register(client, bands)
    conn = open_library_db(bands)
    ex = [_face(conn, _index(conn, bands, _picture(bands / "KESTREL" / f"k{i}.png", 100 + i)), _near(KESTREL)) for i in range(3)]
    kestrel = teach.add_examples(conn, ex, name="Kestrel")
    conn.close()
    assert client.put(f"/v1/libraries/{k_id}/teach/people/{kestrel}/primary-location",
                      json={"path": str(bands / "KESTREL")}).status_code == 200
    example_cache.refresh(client.app.state.registry, [k_id])
    return bands, k_id


def test_copies_across_folders_are_found_and_never_filed(tmp_path):
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        bands, k_id = _bands_with_kestrel(client, tmp_path)
        downloads = tmp_path / "Downloads"
        d_id = _register(client, downloads)
        client.put("/v1/libraries/watch", json={"path": str(downloads), "watched": True, "faces": True})
        client.put(f"/v1/libraries/{d_id}/auto-file", json={"enabled": True})

        exact = downloads / "k0 copy.png"
        exact.write_bytes((bands / "KESTREL" / "k0.png").read_bytes())
        look = _picture(downloads / "k1 resaved.jpg", 101, "JPEG")  # the same picture, re-encoded
        new = _picture(downloads / "new.png", 999)
        conn = open_library_db(downloads)
        for p in (exact, look, new):
            _face(conn, _index(conn, downloads, p), _near(KESTREL))
        conn.commit()
        conn.close()

        client.app.state.ingest_worker._on_batch_done(d_id, [str(exact), str(look), str(new)])
        job = next(j for j in client.app.state.job_manager._jobs.values() if j.type == "arrivals")
        assert (job.state, job.triggered_by, job.library_id) == ("succeeded", "watcher", d_id)
        res = job.result
        assert set(res) == RESULT_KEYS
        assert (res["folder"], res["new"], res["copies"], res["filed"], res["filed_to"]) == ("Downloads", 3, 2, 1, ["Kestrel"])
        assert res["exact_copies"] == [{"id": res["exact_copies"][0]["id"], "path": str(exact),
                                        "other_path": str(bands / "KESTREL" / "k0.png"), "other_folder": str(Path("BANDS/KESTREL"))}]
        assert exact.exists() and look.exists()                      # copies stay where they arrived
        assert (bands / "KESTREL" / "new.png").exists() and not new.exists()

        inbox = client.get("/v1/inbox").json()
        assert set(inbox) == {"watching", "filed", "unknown_groups", "copies", "group_pictures", "needs_home"}
        assert {(c["kind"], c["path"], c["other_library_id"]) for c in inbox["copies"]} == {
            ("exact", str(exact), k_id), ("lookalike", str(look), k_id)}
        [filed] = inbox["filed"]
        assert (filed["library_id"], filed["person_names"], filed["count"], filed["can_undo"]) == (d_id, ["Kestrel"], 1, True)
        assert filed["sample_paths"] == [str(bands / "KESTREL" / "new.png")] and isinstance(filed["id"], int)

        # A second batch with the same copy doesn't ask twice.
        client.app.state.ingest_worker._on_batch_done(d_id, [str(exact)])
        assert len(client.get("/v1/inbox").json()["copies"]) == 2


def test_batch_reads_examples_from_the_cache_not_from_offline_libraries(tmp_path, monkeypatch):
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        vault = tmp_path / "VAULT"
        v_id = _register(client, vault)
        conn = open_library_db(vault)
        teach.add_examples(conn, [_face(conn, _index(conn, vault, _picture(vault / f"w{i}.png", 200 + i)), _near(WILLOW))
                                  for i in range(3)], name="Willow")
        conn.close()
        example_cache.refresh(client.app.state.registry, [v_id])
        vault.rename(tmp_path / "VAULT-locked")                      # the vault is offline now

        downloads = tmp_path / "Downloads"
        d_id = _register(client, downloads)
        conn = open_library_db(downloads)
        face = _face(conn, _index(conn, downloads, _picture(downloads / "a.png", 1)), _near(WILLOW))
        conn.commit()
        conn.close()

        probed = []
        monkeypatch.setattr("mediamind.store.db.is_root_reachable", lambda root: probed.append(root) or False)
        monkeypatch.setattr("mediamind.core.copies.reachable_now", lambda root: probed.append(root) or False)
        monkeypatch.setattr(teach, "pool_foreign_examples", lambda *a, **k: pytest.fail("opened other libraries"))
        started = time.monotonic()
        arrivals.run_batch(client.app.state.registry, d_id, [str(downloads / "a.png")], P)
        # The offline vault is never touched. The app's own threads may probe Downloads meanwhile.
        assert time.monotonic() - started < 2 and not [p for p in probed if "VAULT" in str(p)]
        conn = open_library_db(downloads)
        assert conn.execute("SELECT p.name FROM faces f JOIN persons p ON p.id = f.person_id WHERE f.id = ?",
                            (face,)).fetchone()["name"] == "Willow"
        conn.close()


def test_naming_through_the_api_refreshes_the_cache(tmp_path):
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        lib = tmp_path / "A"
        a_id = _register(client, lib)
        conn = open_library_db(lib)
        fid = _face(conn, _index(conn, lib, _picture(lib / "x.png", 3)), _near(KESTREL))
        conn.commit()
        conn.close()
        assert client.post(f"/v1/libraries/{a_id}/teach/examples", json={"face_ids": [fid], "name": "Kestrel"}).status_code == 200
        gp = gp_store.open_global_db()
        try:
            for _ in range(100):
                rows = [name for lib_id, _, _, name in example_cache.rows(gp) if lib_id == a_id]
                if rows:
                    break
                time.sleep(0.05)
            assert rows == ["Kestrel"]
        finally:
            gp.close()


def _arrive(client, root: Path, lib_id: str, files: list[tuple[str, list[np.ndarray]]], kind="image", same_bytes=False):
    """Index files with faces (one face per embedding; several = a video's frames) and run a batch."""
    conn = open_library_db(root)
    paths = []
    for i, (name, embs) in enumerate(files):
        p = root / name
        if same_bytes:
            p.write_bytes(b"identical")
        elif kind == "video":
            p.write_bytes(name.encode() * 100)
        else:
            _picture(p, zlib.crc32(name.encode()))
        fid = _index(conn, root, p, kind=kind)
        for frame, e in enumerate(embs):
            _face(conn, fid, e, frame=frame)
        paths.append(str(p))
    conn.commit()
    conn.close()
    return arrivals.run_batch(client.app.state.registry, lib_id, paths, P)


def test_unknown_faces_become_a_group_in_the_third_file(tmp_path):
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        downloads = tmp_path / "Downloads"
        d_id = _register(client, downloads)
        res = _arrive(client, downloads, d_id, [("1.png", [_near(STRANGER)]), ("2.png", [_near(STRANGER)])])
        assert res["unknown_groups"] == 0 and client.get("/v1/inbox").json()["unknown_groups"] == []
        res = _arrive(client, downloads, d_id, [("3.png", [_near(STRANGER)]), ("other.png", [_near(STRANGER2)])])
        assert res["unknown_groups"] == 1
        [group] = client.get("/v1/inbox").json()["unknown_groups"]
        assert group["file_count"] == 3 and len(group["faces"]) == 3
        assert {f["library_id"] for f in group["faces"]} == {d_id}
        # Another picture of them joins the group instead of starting another.
        assert _arrive(client, downloads, d_id, [("4.png", [_near(STRANGER)])])["unknown_groups"] == 0
        assert client.get("/v1/inbox").json()["unknown_groups"][0]["file_count"] == 4
        # The existing face thumbnail route serves the group's faces.
        face = group["faces"][0]
        assert client.get(f"/v1/libraries/{d_id}/faces/{face['face_id']}/thumbnail").status_code == 200


def test_who_s_who_opens_on_a_watched_folder_that_was_never_scanned(tmp_path):
    """Its faces came in through the watcher, which records no scan; "Choose folders" leads here."""
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        downloads = tmp_path / "Downloads"
        d_id = _register(client, downloads)
        assert client.get(f"/v1/libraries/{d_id}/teach/people").status_code == 409
        _arrive(client, downloads, d_id, [("1.png", [_near(STRANGER)])])
        assert client.get(f"/v1/libraries/{d_id}/teach/people").status_code == 200
        assert client.get(f"/v1/libraries/{d_id}/teach/groups").status_code == 200


def test_video_frames_and_exact_copies_count_once(tmp_path):
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        downloads = tmp_path / "Downloads"
        d_id = _register(client, downloads)
        res = _arrive(client, downloads, d_id, [("clip.mp4", [_near(STRANGER) for _ in range(3)])], kind="video")
        assert res["unknown_groups"] == 0
        other = tmp_path / "Phone"
        o_id = _register(client, other)
        res = _arrive(client, other, o_id, [("a.jpg", [_near(STRANGER2)]), ("a (1).jpg", [_near(STRANGER2)])],
                      same_bytes=True)
        assert res["unknown_groups"] == 0                              # one file, twice
        res = _arrive(client, other, o_id, [("b.png", [_near(STRANGER2)])])
        assert res["unknown_groups"] == 0                              # still only two files


def test_naming_and_dismissing_groups(tmp_path):
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        downloads = tmp_path / "Downloads"
        d_id = _register(client, downloads)
        _arrive(client, downloads, d_id, [(f"s{i}.png", [_near(STRANGER)]) for i in range(3)]
                + [(f"t{i}.png", [_near(STRANGER2)]) for i in range(3)])
        groups = client.get("/v1/inbox").json()["unknown_groups"]
        assert len(groups) == 2
        first, second = groups

        res = client.post(f"/v1/inbox/unknown-groups/{first['id']}/name", json={"name": "Nimbus"}).json()
        assert res["status"] == "started" and _job(client, res["job_id"]).state == "succeeded"
        gp = gp_store.open_global_db()
        assert [(lib_id, name) for lib_id, _, _, name in example_cache.rows(gp)] == [(d_id, "Nimbus")] * 3
        gp.close()
        conn = open_library_db(downloads)
        named = {r["id"] for r in conn.execute(
            "SELECT f.id FROM faces f JOIN persons p ON p.id = f.person_id WHERE p.name = 'Nimbus'")}
        assert {f["face_id"] for f in first["faces"]} <= named
        conn.close()

        assert client.post(f"/v1/inbox/unknown-groups/{second['id']}/dismiss").json() == {"status": "ok"}
        conn = open_library_db(downloads)
        gone = [f["face_id"] for f in second["faces"]]
        assert conn.execute("SELECT COUNT(*) FROM faces WHERE id IN (%s)" % ",".join("?" * len(gone)), gone).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM rejected_face_regions").fetchone()[0] == 3
        conn.close()
        assert client.get("/v1/inbox").json()["unknown_groups"] == []
        assert client.post(f"/v1/inbox/unknown-groups/{second['id']}/dismiss").status_code == 404


def test_a_rescan_that_renumbers_faces_does_not_let_a_group_touch_other_faces(tmp_path):
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        downloads = tmp_path / "Downloads"
        d_id = _register(client, downloads)
        _arrive(client, downloads, d_id, [(f"s{i}.png", [_near(STRANGER)]) for i in range(3)])
        [group] = client.get("/v1/inbox").json()["unknown_groups"]
        ids = [f["face_id"] for f in group["faces"]]
        conn = open_library_db(downloads)
        for fid in ids:  # the same ids now hold someone else's faces
            emb = np.frombuffer(conn.execute("SELECT embedding FROM faces WHERE id = ?", (fid,)).fetchone()[0], np.float32)
            conn.execute("UPDATE main.faces SET embedding = ? WHERE id = ?", (np.roll(emb, 7).tobytes(), fid))
        conn.commit()
        conn.close()

        assert client.post(f"/v1/inbox/unknown-groups/{group['id']}/dismiss").json() == {"status": "ok"}
        conn = open_library_db(downloads)
        assert conn.execute("SELECT COUNT(*) FROM faces WHERE id IN (%s)" % ",".join("?" * len(ids)), ids).fetchone()[0] == 3
        assert conn.execute("SELECT COUNT(*) FROM rejected_face_regions").fetchone()[0] == 0
        conn.close()


def test_copy_remove_goes_to_the_recycle_bin_and_refuses_a_changed_file(tmp_path, monkeypatch):
    trashed = []
    monkeypatch.setattr("send2trash.send2trash", lambda p: trashed.append(p))
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        a, b = tmp_path / "A", tmp_path / "B"
        a_id, b_id = _register(client, a), _register(client, b)
        conn = open_library_db(a)
        _index(conn, a, _picture(a / "orig.png", 5))
        conn.close()
        for name in ("c1.png", "c2.png"):
            (b / name).write_bytes((a / "orig.png").read_bytes())
        conn = open_library_db(b)
        for name in ("c1.png", "c2.png"):
            _index(conn, b, b / name)
        conn.close()
        res = arrivals.run_batch(client.app.state.registry, b_id, [str(b / "c1.png")], P)
        res2 = arrivals.run_batch(client.app.state.registry, b_id, [str(b / "c2.png")], P)
        c1, c2 = res["exact_copies"][0]["id"], res2["exact_copies"][0]["id"]

        assert client.post(f"/v1/inbox/copies/{c1}/remove").json() == {"status": "ok"}
        assert trashed == [str(b / "c1.png")]

        (b / "c2.png").write_bytes(b"changed since")
        r = client.post(f"/v1/inbox/copies/{c2}/remove")
        assert r.status_code == 409 and trashed == [str(b / "c1.png")]
        assert client.post(f"/v1/inbox/copies/{c2}/keep").json() == {"status": "ok"}
        assert not {c1, c2} & {c["id"] for c in client.get("/v1/inbox").json()["copies"]}

        (b / "c3.png").write_bytes((a / "orig.png").read_bytes())
        conn = open_library_db(b)
        _index(conn, b, b / "c3.png")
        conn.close()
        c3 = arrivals.run_batch(client.app.state.registry, b_id, [str(b / "c3.png")], P)["exact_copies"][0]
        monkeypatch.setattr("mediamind.core.safety.recycle_bin_supported", lambda _p: False)
        r = client.post(f"/v1/inbox/copies/{c3['id']}/remove")  # a vault: not without asking
        assert r.status_code == 409 and (b / "c3.png").exists()
        monkeypatch.setattr("mediamind.core.safety.recycle_bin_supported", lambda _p: True)
        Path(c3["other_path"]).unlink()  # the other copy went away: this one is now the last
        r = client.post(f"/v1/inbox/copies/{c3['id']}/remove")
        assert r.status_code == 409 and trashed == [str(b / "c1.png")]


def test_undo_a_filed_batch_puts_it_back_and_it_is_not_filed_again(tmp_path):
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        bands, _ = _bands_with_kestrel(client, tmp_path)
        downloads = tmp_path / "Downloads"
        d_id = _register(client, downloads)
        client.put(f"/v1/libraries/{d_id}/auto-file", json={"enabled": True})
        res = _arrive(client, downloads, d_id, [("new.png", [_near(KESTREL)])])
        assert res["filed"] == 1 and (bands / "KESTREL" / "new.png").exists()
        [filed] = client.get("/v1/inbox").json()["filed"]
        undo = client.post(f"/v1/inbox/filed/{filed['id']}/undo").json()
        assert undo["status"] == "started" and _job(client, undo["job_id"]).state == "succeeded"
        assert (downloads / "new.png").exists() and not (bands / "KESTREL" / "new.png").exists()
        assert client.get("/v1/inbox").json()["filed"] == []

        # Back in Downloads, the watcher picks it up again: it stays.
        res = _arrive_again(client, downloads, d_id, "new.png")
        assert res["filed"] == 0 and (downloads / "new.png").exists()


def _arrive_again(client, root, lib_id, name, never_file=frozenset()):
    conn = open_library_db(root)
    fid = _index(conn, root, root / name)
    _face(conn, fid, _near(KESTREL))
    conn.commit()
    conn.close()
    return arrivals.run_batch(client.app.state.registry, lib_id, [str(root / name)], P, never_file=never_file)


def test_files_found_by_a_catch_up_are_never_filed_by_themselves(tmp_path):
    """They may be old files an interrupted first scan never reached, not new arrivals."""
    import os

    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        bands, _ = _bands_with_kestrel(client, tmp_path)
        downloads = tmp_path / "Downloads"
        d_id = _register(client, downloads)
        client.put(f"/v1/libraries/{d_id}/auto-file", json={"enabled": True})
        _picture(downloads / "old.png", 7)
        res = _arrive_again(client, downloads, d_id, "old.png", never_file={os.path.normcase(str(downloads / "old.png"))})
        assert res["filed"] == 0 and (downloads / "old.png").exists()

        w = client.app.state.watcher
        w._caught_up_paths.add(os.path.normcase(str(downloads / "x.png")))
        asked = "X.png" if os.name == "nt" else "x.png"  # only Windows paths ignore case
        assert w.take_caught_up([str(downloads / asked), str(downloads / "y.png")]) == {os.path.normcase(str(downloads / "x.png"))}
        assert w.take_caught_up([str(downloads / "x.png")]) == set()  # handed out once


def test_dismissed_filed_batch_leaves_the_inbox(tmp_path):
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        bands, _ = _bands_with_kestrel(client, tmp_path)
        downloads = tmp_path / "Downloads"
        d_id = _register(client, downloads)
        client.put(f"/v1/libraries/{d_id}/auto-file", json={"enabled": True})
        client.app.state.registry.set_watched(d_id, True)
        _arrive(client, downloads, d_id, [("new.png", [_near(KESTREL)])])
        inbox = client.get("/v1/inbox").json()
        assert inbox["watching"] == {"count": 1, "names": ["Downloads"]}
        assert client.post(f"/v1/inbox/filed/{inbox['filed'][0]['id']}/dismiss").json() == {"status": "ok"}
        assert client.get("/v1/inbox").json()["filed"] == []


def test_fingerprints_backfill_and_buffered_flush(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_INDEX", "folders")  # the one index has nothing to copy
    monkeypatch.setattr(fingerprints, "_FLUSH_SECONDS", 3600)
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        lib = tmp_path / "Old"
        l_id = _register(client, lib)
        conn = open_library_db(lib)
        insert(conn, "INSERT INTO files (path, kind, size, mtime, content_hash, decoded_ok) VALUES ('x.jpg', 'image', 1, 0, 'hx', 1)")
        conn.commit()
        conn.close()
        assert fingerprints.backfill(client.app.state.registry.list()) == 1
        gp = gp_store.open_global_db()
        assert gp.execute("SELECT library_id FROM fingerprints WHERE path = ?", (str(lib / "x.jpg"),)).fetchone()[0] == l_id

        # Hashing writes nothing to the global index until a flush (no commit per file).
        conn = open_library_db(lib)
        _index(conn, lib, _picture(lib / "y.png", 8))
        conn.close()
        assert gp.execute("SELECT COUNT(*) FROM fingerprints WHERE path = ?", (str(lib / "y.png"),)).fetchone()[0] == 0
        fingerprints.flush()
        assert gp.execute("SELECT COUNT(*) FROM fingerprints WHERE path = ?", (str(lib / "y.png"),)).fetchone()[0] == 1
        gp.close()


def test_a_named_person_without_a_home_folder_is_offered_one(tmp_path):
    """Willow is named in VAULT and has no folder: her arrival asks for one, once per name,
    until a folder is chosen or the user says not now."""
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        vault = tmp_path / "VAULT"
        v_id = _register(client, vault)
        conn = open_library_db(vault)
        teach.add_examples(conn, [_face(conn, _index(conn, vault, _picture(vault / f"w{i}.png", 200 + i)), _near(WILLOW))
                                  for i in range(3)], name="Willow")
        conn.close()
        example_cache.refresh(client.app.state.registry, [v_id])
        downloads = tmp_path / "Downloads"
        d_id = _register(client, downloads)
        client.app.state.registry.set_watched(d_id, True)

        res = _arrive(client, downloads, d_id, [("a.png", [_near(WILLOW)]), ("b.png", [_near(WILLOW)])])
        assert (res["filed"], res["needs_home"]) == (0, ["Willow"])
        [home] = client.get("/v1/inbox").json()["needs_home"]
        assert (home["name"], home["library_id"], home["count"]) == ("Willow", d_id, 2)

        willow_home = tmp_path / "People" / "Willow"
        willow_home.mkdir(parents=True)
        assert client.put(f"/v1/libraries/{d_id}/teach/people/{home['person_id']}/primary-location",
                          json={"path": str(willow_home)}).status_code == 200
        assert client.get("/v1/inbox").json()["needs_home"] == []
        assert _arrive(client, downloads, d_id, [("c.png", [_near(WILLOW)])])["needs_home"] == []

        # Not now: the same name is not asked about again.
        client.put(f"/v1/libraries/{d_id}/teach/people/{home['person_id']}/primary-location", json={"path": None})
        assert len(client.get("/v1/inbox").json()["needs_home"]) == 1
        assert client.post("/v1/inbox/needs-home/dismiss", json={"name": " willow "}).json() == {"status": "ok"}
        assert client.get("/v1/inbox").json()["needs_home"] == []
        assert client.post("/v1/inbox/needs-home/dismiss", json={"name": "  "}).status_code == 422


def _watcher_batch(client, root: Path, lib_id: str, files: list[tuple[str, np.ndarray]]) -> dict:
    """Index pictures with one face each and hand them to the watcher's own arrivals runner."""
    client.app.state.watcher.stop()  # the real one would ingest these too, racing this batch
    conn = open_library_db(root)
    paths = []
    for name, emb in files:
        p = _picture(root / name, zlib.crc32(name.encode()))
        _face(conn, _index(conn, root, p), emb)
        paths.append(str(p))
    conn.commit()
    conn.close()
    client.app.state.ingest_worker._on_batch_done(lib_id, paths)
    return [j for j in client.app.state.job_manager._jobs.values() if j.type == "arrivals"][-1].result


def test_a_copies_only_watched_folder_checks_copies_and_leaves_faces_alone(tmp_path):
    """Watching starts copies-only: strangers in Downloads never reach Suggestions, nothing is
    matched or filed, and a copy of a picture from BANDS is still caught."""
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        bands, _ = _bands_with_kestrel(client, tmp_path)
        downloads = tmp_path / "Downloads"
        downloads.mkdir()
        status = client.put("/v1/libraries/watch", json={"path": str(downloads), "watched": True}).json()
        assert (status["watched"], status["faces"]) == (True, False)
        d_id = status["library_id"]
        client.put(f"/v1/libraries/{d_id}/auto-file", json={"enabled": True})

        copy = downloads / "k0 copy.png"
        copy.write_bytes((bands / "KESTREL" / "k0.png").read_bytes())
        conn = open_library_db(downloads)
        _index(conn, downloads, copy)
        conn.close()
        client.app.state.ingest_worker._on_batch_done(d_id, [str(copy)])
        res = _watcher_batch(client, downloads, d_id, [("kestrel.png", _near(KESTREL))] +
                             [(f"s{i}.png", _near(STRANGER)) for i in range(3)])
        assert (res["new"], res["filed"], res["questions"], res["unknown_groups"]) == (4, 0, 0, 0)
        assert len(client.get("/v1/inbox").json()["copies"]) == 1
        assert client.get("/v1/inbox").json()["unknown_groups"] == []
        assert (downloads / "kestrel.png").exists()
        conn = open_library_db(downloads)
        assert conn.execute("SELECT COUNT(*) FROM faces WHERE person_id IS NOT NULL").fetchone()[0] == 0
        conn.close()


def test_turning_faces_off_forgets_the_folder_s_strangers(tmp_path):
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        downloads = tmp_path / "Downloads"
        downloads.mkdir()
        body = {"path": str(downloads), "watched": True, "faces": True}
        d_id = client.put("/v1/libraries/watch", json=body).json()["library_id"]
        res = _watcher_batch(client, downloads, d_id, [(f"s{i}.png", _near(STRANGER)) for i in range(3)])
        assert res["unknown_groups"] == 1 and len(client.get("/v1/inbox").json()["unknown_groups"]) == 1

        status = client.put("/v1/libraries/watch", json={**body, "faces": False}).json()
        assert (status["watched"], status["faces"]) == (True, False)
        assert client.get("/v1/inbox").json()["unknown_groups"] == []
        # Stopping and watching again keeps the folder's choice.
        client.put("/v1/libraries/watch", json={"path": str(downloads), "watched": False})
        assert client.put("/v1/libraries/watch", json={"path": str(downloads), "watched": True}).json()["faces"] is False
        # A subfolder follows the folder that covers it.
        (downloads / "sub").mkdir()
        client.put("/v1/libraries/watch", json=body)
        assert client.get("/v1/libraries/watch", params={"path": str(downloads / "sub")}).json()["faces"] is True


def test_unwatching_a_folder_that_looked_for_faces_forgets_its_strangers(tmp_path):
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        downloads = tmp_path / "Downloads"
        downloads.mkdir()
        body = {"path": str(downloads), "watched": True, "faces": True}
        d_id = client.put("/v1/libraries/watch", json=body).json()["library_id"]
        _watcher_batch(client, downloads, d_id, [(f"s{i}.png", _near(STRANGER)) for i in range(3)])
        assert len(client.get("/v1/inbox").json()["unknown_groups"]) == 1
        client.put("/v1/libraries/watch", json={"path": str(downloads), "watched": False})
        assert client.get("/v1/inbox").json()["unknown_groups"] == []


def test_a_nested_watched_folder_s_arrivals_follow_its_own_faces_switch(tmp_path):
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        photos = tmp_path / "Photos"
        family = photos / "Family"
        family.mkdir(parents=True)
        p_id = client.put("/v1/libraries/watch", json={"path": str(photos), "watched": True}).json()["library_id"]
        status = client.put("/v1/libraries/watch", json={"path": str(family), "watched": True, "faces": True}).json()
        assert status["faces"] is True
        # The watcher reports Family's arrivals under Photos, the folder it actually watches.
        res = _watcher_batch(client, photos, p_id, [(f"Family/s{i}.png", _near(STRANGER)) for i in range(3)])
        assert res["unknown_groups"] == 1


def test_folders_watched_before_the_faces_switch_keep_faces_on(tmp_path):
    from mediamind.core.libraries import LibraryRegistry

    reg_path = tmp_path / "libraries.json"
    reg_path.write_text('{"libraries": [{"id": "a", "path": "A", "name": "A", "watched": true},'
                        ' {"id": "b", "path": "B", "name": "B"}]}', encoding="utf-8")
    reg = LibraryRegistry(reg_path)
    assert (reg.get("a").watch_faces, reg.get("b").watch_faces) == (True, False)
    reg.set_watched("b", True)
    assert LibraryRegistry(reg_path).get("b").watch_faces is False


def test_two_groups_become_one_row_or_stay_apart(tmp_path):
    """Suggestions stage 4: "Same person" merges two "Someone new" rows; "Not the same" keeps both."""
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        downloads = tmp_path / "Downloads"
        d_id = _register(client, downloads)
        _arrive(client, downloads, d_id, [(f"s{i}.png", [_near(STRANGER)]) for i in range(3)]
                + [(f"t{i}.png", [_near(STRANGER2)]) for i in range(3)])
        first, second = client.get("/v1/inbox").json()["unknown_groups"]
        assert "maybe_same" in client.get("/v1/suggestions").json()

        assert client.post(f"/v1/inbox/unknown-groups/{first['id']}/apart", json={"other": second["id"]}).json() == {"status": "ok"}
        assert client.get("/v1/suggestions").json()["maybe_same"] == []
        assert len(client.get("/v1/inbox").json()["unknown_groups"]) == 2

        assert client.post(f"/v1/inbox/unknown-groups/{first['id']}/merge", json={"others": [second["id"]]}).json() == {"status": "ok"}
        [group] = client.get("/v1/inbox").json()["unknown_groups"]
        assert group["id"] == first["id"] and group["file_count"] == 6
        assert client.post(f"/v1/inbox/unknown-groups/{first['id']}/merge", json={"others": [second["id"]]}).status_code == 409
        assert client.post(f"/v1/inbox/unknown-groups/{first['id']}/apart", json={"other": second["id"]}).status_code == 409
