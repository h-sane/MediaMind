"""A watched source folder, end to end (the maintainer, 2026-12-14): files dropped into a folder
that was scanned once and is now watched are checked for duplicates and faces by themselves. The
folder's Duplicates page, Who's who and Suggestions show them at once, with no new scan or Sort.

Real path: IngestWorker._process_batch (the watcher's ingest, FakeColorProvider) and then the
`arrivals` job it starts, exactly as a watch event runs them."""

from __future__ import annotations

import shutil
import time
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from mediamind.api.app import create_app
from mediamind.providers.catalog import CatalogEntry, LicenseInfo
from mediamind.providers.manager import ProviderManager
from mediamind.store.db import open_library_db

PROVIDER = "fake-color"
RED, BLUE = (230, 20, 20), (20, 20, 230)


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    entry = CatalogEntry(
        id=PROVIDER, name="Fake Color", description="Test only",
        license=LicenseInfo(name="MIT", url="", commercial_use=True, summary=""),
        downloads=[], archive="none", extract_subdir="", embedding_dim=3, cluster_eps=0.5, kind="fake",
    )
    pm = ProviderManager(tmp_path / "models", catalog=[entry])
    with TestClient(create_app(provider_manager=pm)) as c:
        c.app.state.watcher.stop()  # the test hands the files to the ingest worker itself
        yield c


def _picture(path: Path, color, seed: int, noise: int = 12) -> Path:
    """A face of `color` to FakeColorProvider (its mean colour); the noise keeps each one distinct.
    A dark one has no face."""
    rng = np.random.default_rng(seed)
    base = np.array(color, dtype=np.int16)
    px = np.clip(base + rng.integers(-noise, noise + 1, (96, 96, 3)), 0, 255).astype(np.uint8)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(px).save(path)
    return path


def _group(path: Path) -> Path:
    """Two people in one file: a GIF whose frames are Kestrel, then Willow."""
    frames = [Image.new("RGB", (64, 64), RED), Image.new("RGB", (64, 64), BLUE)]
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=100, loop=0)
    return path


def _wait(client, lib_id, job_id, timeout=60.0) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        snap = client.get(f"/v1/libraries/{lib_id}/scans/{job_id}").json()
        if snap["state"] in ("succeeded", "failed", "cancelled"):
            return snap
        assert time.monotonic() < deadline, snap
        time.sleep(0.05)


def _source_scanned_once(client, tmp_path):
    """SOURCE with 5 duplicate pairs (no faces), Kestrel x3 and Willow x3, scanned for people and
    duplicates once; Kestrel and Willow named, each with a folder of their own in PEOPLE."""
    src = tmp_path / "SOURCE"
    for i in range(5):
        _picture(src / f"plain{i}.png", (2, 2, 2), 500 + i, noise=6)
        shutil.copy(src / f"plain{i}.png", src / f"plain{i} copy.png")
    for i in range(3):
        _picture(src / f"k{i}.png", RED, 100 + i)
        _picture(src / f"w{i}.png", BLUE, 200 + i)
    lib_id = client.post("/v1/libraries", json={"path": str(src)}).json()["id"]
    snap = _wait(client, lib_id, client.post(f"/v1/libraries/{lib_id}/scans",
                                              json={"type": "faces", "with_duplicates": True}).json()["id"])
    assert snap["state"] == "succeeded", snap["error"]
    conn = open_library_db(src)
    people = {}
    for name, file in (("Kestrel", "k0.png"), ("Willow", "w0.png")):
        people[name] = conn.execute("SELECT f.person_id FROM faces f JOIN files fi ON fi.id = f.file_id WHERE fi.path = ?",
                                    (file,)).fetchone()[0]
    conn.close()
    for name, pid in people.items():
        assert client.patch(f"/v1/libraries/{lib_id}/persons/{pid}", json={"name": name}).status_code == 200
        home = tmp_path / "PEOPLE" / name.upper()
        home.mkdir(parents=True)
        assert client.put(f"/v1/libraries/{lib_id}/teach/people/{pid}/primary-location",
                          json={"path": str(home)}).status_code == 200
    status = client.put("/v1/libraries/watch", json={"path": str(src), "watched": True, "role": "inbox"}).json()
    assert status["faces"]
    return src, lib_id


def _drop(client, lib_id, paths) -> tuple[dict, float]:
    """What a watch event does with these files: the ingest worker's batch, then its arrivals job."""
    started = time.perf_counter()
    client.app.state.ingest_worker._process_batch(lib_id, [str(p) for p in paths])
    took = time.perf_counter() - started
    job = [j for j in client.app.state.job_manager._jobs.values() if j.type == "arrivals"][-1]
    assert job.state == "succeeded", job.error
    return job.result, took


def _entries(client) -> dict:
    return {e["key"]: e for e in client.get("/v1/notices").json()["entries"]}


def _copies_on_page(client, lib_id) -> int:
    """The copies the folder's Duplicates page lists (every file of a set but one)."""
    page = client.get(f"/v1/libraries/{lib_id}/duplicates")
    assert page.status_code == 200, page.text
    return sum(len(g["files"]) - 1 for g in page.json()["groups"])


def test_files_dropped_in_a_watched_folder_show_everywhere_at_once(client, tmp_path):
    src, lib_id = _source_scanned_once(client, tmp_path)
    key = lambda kind, *rest: ":".join([kind, lib_id, *rest])
    before = _entries(client)
    assert before[key("duplicates")]["count"] == 5 and _copies_on_page(client, lib_id) == 5
    assert before[key("person", "kestrel")]["count"] == 3
    stats = client.get(f"/v1/libraries/{lib_id}/teach/stats").json()
    assert stats["no_faces"] == 10

    shutil.copy(src / "plain0.png", src / "plain0 again.png")  # a third copy of a pair
    shutil.copy(src / "plain1.png", src / "plain1 again.png")
    shutil.copy(src / "plain1.png", src / "plain1 again 2.png")  # copies that arrive together
    drops = [src / "plain0 again.png", src / "plain1 again.png", src / "plain1 again 2.png",
             _picture(src / "k-new.png", RED, 900),            # Kestrel alone: ready to move
             _picture(src / "dark-new.png", (2, 2, 2), 901, 6),  # nobody in it
             _group(src / "both.gif"),                         # Kestrel and Willow: a group picture
             _picture(src / "unsure.png", (200, 20, 120), 902)]  # like Kestrel, not sure: "Is this...?"
    result, took = _drop(client, lib_id, drops)

    # The pop-up: what the batch found.
    assert result["new"] == 7
    assert result["duplicates"] == 3 and result["copies_elsewhere"] == 0
    assert (result["ready"], result["ready_for"]) == (1, ["Kestrel"])
    assert result["group_pictures"] == 1 and result["questions"] == 1 and result["no_faces"] == 1

    # Suggestions: the same entries, with the new numbers (no forget, no new scan).
    after = _entries(client)
    assert after[key("duplicates")]["count"] == 8
    assert after[key("person", "kestrel")]["count"] == 4
    assert after[key("groups")]["count"] == 1
    assert after[key("review")]["count"] == 1

    # The folder's pages, opened now.
    assert _copies_on_page(client, lib_id) == 8
    page = client.get(f"/v1/libraries/{lib_id}/duplicates").json()
    plain1 = next(g for g in page["groups"] if any(f["path"] == "plain1.png" for f in g["files"]))
    assert sorted(f["path"] for f in plain1["files"]) == ["plain1 again 2.png", "plain1 again.png", "plain1 copy.png", "plain1.png"]
    assert sum(f["suggested_keep"] for f in plain1["files"]) == 1
    ready = {p["name"]: p for p in client.get(f"/v1/libraries/{lib_id}/inbox/ready").json()["people"]}
    assert ready["Kestrel"]["ready"] == 4 and ready["Willow"]["ready"] == 3
    assert ready["Kestrel"]["groups"]["waiting"] == ["both.gif"]
    assert [q["path"] for q in client.get(f"/v1/libraries/{lib_id}/pending").json()] == ["unsure.png"]
    stats = client.get(f"/v1/libraries/{lib_id}/teach/stats").json()
    assert stats["no_faces"] == 10 + 4  # the dark picture and the three copies of dark ones

    # Speed: the fake model costs nothing, so this is MediaMind's own work for 7 files.
    # A disk that stands still for a moment is not that: a wait of ours would be there every time.
    until, again = time.monotonic() + 60, 0
    while took >= 5 and time.monotonic() < until:
        again += 1
        _, took = _drop(client, lib_id, [_picture(src / f"k-{again}-{i}.png", RED, 1000 + 10 * again + i) for i in range(7)])
    print(f"watch path: {took * 1000 / len(drops):.0f} ms a file")
    assert took < 5


def test_a_folder_checked_for_people_only_gets_a_duplicates_page_from_the_watch(client, tmp_path):
    src = tmp_path / "SOURCE"
    _picture(src / "a.png", RED, 1)
    lib_id = client.post("/v1/libraries", json={"path": str(src)}).json()["id"]
    snap = _wait(client, lib_id, client.post(f"/v1/libraries/{lib_id}/scans", json={"type": "faces"}).json()["id"])
    assert snap["state"] == "succeeded"
    assert client.get(f"/v1/libraries/{lib_id}/duplicates").status_code == 404  # never checked
    client.put("/v1/libraries/watch", json={"path": str(src), "watched": True, "role": "inbox"})
    shutil.copy(src / "a.png", src / "a copy.png")
    result, _ = _drop(client, lib_id, [src / "a copy.png"])
    assert result["duplicates"] == 1
    assert _copies_on_page(client, lib_id) == 1
    assert _entries(client)[f"duplicates:{lib_id}"]["count"] == 1


def test_a_set_the_user_called_not_duplicates_stays_set_aside(client, tmp_path):
    src, lib_id = _source_scanned_once(client, tmp_path)
    page = client.get(f"/v1/libraries/{lib_id}/duplicates").json()
    group = next(g for g in page["groups"] if any(f["path"] == "plain2.png" for f in g["files"]))
    assert client.post(f"/v1/libraries/{lib_id}/duplicates/groups/{group['id']}/dismiss").status_code == 200
    shutil.copy(src / "plain2.png", src / "plain2 again.png")
    _drop(client, lib_id, [src / "plain2 again.png"])
    page = client.get(f"/v1/libraries/{lib_id}/duplicates").json()
    assert group["id"] not in {g["id"] for g in page["groups"]}
    new = [g for g in page["groups"] if any(f["path"] == "plain2 again.png" for f in g["files"])]
    assert len(new) == 1 and len(new[0]["files"]) == 2  # a new set: the new copy and one it copies


def test_a_copy_of_a_file_in_another_folder_counts_where_it_landed(client, tmp_path):
    """A new file in SOURCE that copies one in OTHER (another scanned folder) is found against the
    whole index, counts toward SOURCE's duplicates entry only, is listed for SOURCE's Duplicates
    page, and leaves both once the user keeps both."""
    src, lib_id = _source_scanned_once(client, tmp_path)
    other = tmp_path / "OTHER"
    _picture(other / "trip.png", (2, 2, 2), 700, noise=6)
    other_id = client.post("/v1/libraries", json={"path": str(other)}).json()["id"]
    snap = _wait(client, other_id, client.post(f"/v1/libraries/{other_id}/scans",
                                                json={"type": "dedupe"}).json()["id"])
    assert snap["state"] == "succeeded", snap["error"]
    before = _entries(client)[f"duplicates:{lib_id}"]["count"]

    shutil.copy(other / "trip.png", src / "trip from phone.png")
    result, _ = _drop(client, lib_id, [src / "trip from phone.png"])
    assert result["copies_elsewhere"] == 1 and result["duplicates"] == 0

    entries = _entries(client)
    assert entries[f"duplicates:{lib_id}"]["count"] == before + 1
    assert entries[f"duplicates:{lib_id}"]["elsewhere"] == 1
    assert f"duplicates:{other_id}" not in entries  # counted once, where it landed
    copies = [c for c in client.get("/v1/inbox").json()["copies"] if c["library_id"] == lib_id]
    assert [Path(c["other_path"]).name for c in copies] == ["trip.png"]

    assert client.post(f"/v1/inbox/copies/{copies[0]['id']}/keep").status_code == 200
    assert _entries(client)[f"duplicates:{lib_id}"]["count"] == before


def test_a_copy_in_its_own_folder_is_preferred_and_lookalikes_arriving_together_pair(client, tmp_path):
    src, lib_id = _source_scanned_once(client, tmp_path)
    other = tmp_path / "OTHER"
    other.mkdir()
    shutil.copy(src / "plain2.png", other / "plain2.png")  # the same picture in another folder too
    other_id = client.post("/v1/libraries", json={"path": str(other)}).json()["id"]
    assert _wait(client, other_id, client.post(f"/v1/libraries/{other_id}/scans",
                                                json={"type": "dedupe"}).json()["id"])["state"] == "succeeded"
    before = _copies_on_page(client, lib_id)

    shutil.copy(src / "plain2.png", src / "plain2 again.png")
    look = _picture(src / "look a.png", (2, 2, 2), 800, noise=6)
    px = np.asarray(Image.open(look)).astype(np.int16)
    Image.fromarray(np.clip(px + 1, 0, 255).astype(np.uint8)).save(src / "look b.png")  # nearly the same
    result, _ = _drop(client, lib_id, [src / "plain2 again.png", look, src / "look b.png"])

    assert result["copies_elsewhere"] == 0  # the copy in SOURCE itself was chosen
    assert _copies_on_page(client, lib_id) == before + 2
