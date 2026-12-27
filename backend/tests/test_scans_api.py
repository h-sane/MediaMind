"""Tests for scan job API routes (B4)."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from mediamind.api.app import create_app


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    with TestClient(create_app()) as c:
        yield c


def _make_dup_library(root: Path) -> tuple[Path, Path]:
    """Two identical images — will produce exactly one duplicate group."""
    a = root / "a.jpg"
    b = root / "b.jpg"
    img = Image.new("RGB", (64, 64), (100, 150, 200))
    img.save(a)
    b.write_bytes(a.read_bytes())
    return a, b


def _add_library(client, path: Path) -> str:
    res = client.post("/v1/libraries", json={"path": str(path)})
    assert res.status_code == 201
    return res.json()["id"]


def _wait_job(client, lib_id, job_id, timeout=30.0) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        snap = client.get(f"/v1/libraries/{lib_id}/scans/{job_id}").json()
        if snap["state"] in ("succeeded", "failed", "cancelled"):
            return snap
        if time.monotonic() > deadline:
            raise TimeoutError(f"Job {job_id} stuck in {snap['state']}")
        time.sleep(0.05)


# ---------------------------------------------------------------------------
# Start / status / cancel
# ---------------------------------------------------------------------------

def test_start_dedupe_scan_returns_202(client, tmp_path):
    lib_dir = tmp_path / "photos"
    lib_dir.mkdir()
    _make_dup_library(lib_dir)
    lib_id = _add_library(client, lib_dir)

    res = client.post(f"/v1/libraries/{lib_id}/scans", json={"type": "dedupe"})
    assert res.status_code == 202
    snap = res.json()
    assert snap["library_id"] == lib_id
    assert snap["type"] == "dedupe"
    assert snap["state"] in ("queued", "running", "succeeded")


def test_scan_reaches_succeeded(client, tmp_path):
    lib_dir = tmp_path / "photos"
    lib_dir.mkdir()
    _make_dup_library(lib_dir)
    lib_id = _add_library(client, lib_dir)

    res = client.post(f"/v1/libraries/{lib_id}/scans", json={"type": "dedupe"})
    snap = _wait_job(client, lib_id, res.json()["id"])
    assert snap["state"] == "succeeded"
    assert snap["result"]["groups"] == 1


def test_get_scan_status(client, tmp_path):
    lib_dir = tmp_path / "photos"
    lib_dir.mkdir()
    _make_dup_library(lib_dir)
    lib_id = _add_library(client, lib_dir)

    job_id = client.post(f"/v1/libraries/{lib_id}/scans", json={"type": "dedupe"}).json()["id"]
    _wait_job(client, lib_id, job_id)

    snap = client.get(f"/v1/libraries/{lib_id}/scans/{job_id}").json()
    assert snap["id"] == job_id
    assert snap["state"] == "succeeded"


def test_scan_results_persisted_to_db(client, tmp_path):
    lib_dir = tmp_path / "photos"
    lib_dir.mkdir()
    _make_dup_library(lib_dir)
    lib_id = _add_library(client, lib_dir)

    job_id = client.post(f"/v1/libraries/{lib_id}/scans", json={"type": "dedupe"}).json()["id"]
    _wait_job(client, lib_id, job_id)

    dups = client.get(f"/v1/libraries/{lib_id}/duplicates")
    assert dups.status_code == 200
    body = dups.json()
    assert body["scan_id"] == job_id
    assert body["summary"]["groups"] == 1


def test_a_scan_asked_for_twice_is_the_same_scan(client, tmp_path, monkeypatch):
    lib_dir = tmp_path / "photos"
    lib_dir.mkdir()
    _make_dup_library(lib_dir)
    lib_id = _add_library(client, lib_dir)

    import threading
    block = threading.Event()

    original_find = None

    def slow_find(*args, **kwargs):
        block.wait(timeout=5)
        return original_find(*args, **kwargs)

    import mediamind.api.routes.scans as scans_module
    import mediamind.core.dedupe as dedupe_module
    original_find = dedupe_module.find_duplicates
    monkeypatch.setattr(scans_module, "find_duplicates", slow_find)

    res1 = client.post(f"/v1/libraries/{lib_id}/scans", json={"type": "dedupe"})
    assert res1.status_code == 202

    import time; time.sleep(0.05)  # let the worker thread start

    res2 = client.post(f"/v1/libraries/{lib_id}/scans", json={"type": "dedupe"})
    assert (res2.status_code, res2.json()["id"]) == (202, res1.json()["id"])
    block.set()


def test_cancel_scan(client, tmp_path, monkeypatch):
    lib_dir = tmp_path / "photos"
    lib_dir.mkdir()
    _make_dup_library(lib_dir)
    lib_id = _add_library(client, lib_dir)

    import threading
    started = threading.Event()
    block = threading.Event()

    def slow_find(files, **kwargs):
        started.set()
        block.wait(timeout=5)
        should_cancel = kwargs.get("should_cancel")
        if should_cancel and should_cancel():
            return []
        return []

    import mediamind.api.routes.scans as scans_module
    monkeypatch.setattr(scans_module, "find_duplicates", slow_find)

    res = client.post(f"/v1/libraries/{lib_id}/scans", json={"type": "dedupe"})
    job_id = res.json()["id"]
    started.wait(timeout=5)

    cancel = client.delete(f"/v1/libraries/{lib_id}/scans/{job_id}")
    assert cancel.status_code == 202
    block.set()

    snap = _wait_job(client, lib_id, job_id)
    assert snap["state"] == "cancelled"


# ---------------------------------------------------------------------------
# Concurrent scan types (dedupe + faces are independent; same type still 409s)
# ---------------------------------------------------------------------------

@pytest.fixture
def faces_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Client whose app has an installed (fake) face provider."""
    from mediamind.providers.catalog import CatalogEntry, LicenseInfo
    from mediamind.providers.manager import ProviderManager

    entry = CatalogEntry(
        id="fake-color",
        name="Fake Color",
        description="Test only",
        license=LicenseInfo(name="MIT", url="", commercial_use=True, summary=""),
        downloads=[],
        archive="none",
        extract_subdir="",
        embedding_dim=3,
        cluster_eps=0.5,
        kind="fake",
    )
    pm = ProviderManager(tmp_path / "models", catalog=[entry])
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    with TestClient(create_app(provider_manager=pm)) as c:
        yield c


def test_a_faces_scan_queues_behind_a_dedupe_scan_of_the_same_drive(faces_client, tmp_path, monkeypatch):
    """A second scan type is accepted and waits its turn (one long scan per drive,
    docs/WORK_SCHEDULING.md); a second scan of the same type is the first one."""
    client = faces_client
    lib_dir = tmp_path / "photos"
    lib_dir.mkdir()
    _make_dup_library(lib_dir)
    lib_id = _add_library(client, lib_dir)

    import threading
    started = threading.Event()
    block = threading.Event()

    import mediamind.api.routes.scans as scans_module
    import mediamind.core.dedupe as dedupe_module
    original_find = dedupe_module.find_duplicates

    def slow_find(*args, **kwargs):
        started.set()
        block.wait(timeout=60)
        return original_find(*args, **kwargs)

    monkeypatch.setattr(scans_module, "find_duplicates", slow_find)

    res_dedupe = client.post(f"/v1/libraries/{lib_id}/scans", json={"type": "dedupe"})
    assert res_dedupe.status_code == 202
    assert started.wait(timeout=30)

    # Different type: accepted, and waits while the dedupe scan reads the drive.
    res_faces = client.post(f"/v1/libraries/{lib_id}/scans", json={"type": "faces"})
    assert res_faces.status_code == 202
    assert res_faces.json()["state"] == "queued"

    # Same type: the scan that runs.
    res_dedupe2 = client.post(f"/v1/libraries/{lib_id}/scans", json={"type": "dedupe"})
    assert res_dedupe2.json()["id"] == res_dedupe.json()["id"]

    time.sleep(0.3)
    faces_mid = client.get(f"/v1/libraries/{lib_id}/scans/{res_faces.json()['id']}").json()
    assert faces_mid["state"] == "queued" and faces_mid["phase"] == "waiting"

    block.set()
    dedupe_snap = _wait_job(client, lib_id, res_dedupe.json()["id"])
    assert dedupe_snap["state"] == "succeeded"
    assert dedupe_snap["result"]["groups"] == 1
    faces_snap = _wait_job(client, lib_id, res_faces.json()["id"])
    assert faces_snap["state"] == "succeeded"


def test_a_dedupe_scan_queues_behind_a_faces_scan_of_the_same_drive(faces_client, tmp_path, monkeypatch):
    """The reverse direction: dedupe is accepted mid-faces-scan and waits; a second faces scan 409s."""
    client = faces_client
    lib_dir = tmp_path / "photos"
    lib_dir.mkdir()
    _make_dup_library(lib_dir)
    lib_id = _add_library(client, lib_dir)

    import threading
    started = threading.Event()
    block = threading.Event()

    import mediamind.core.faces.scan as face_scan_module
    original_scan = face_scan_module.scan_folder

    def slow_scan(root, **kwargs):
        started.set()
        block.wait(timeout=60)
        return original_scan(root, **kwargs)

    monkeypatch.setattr(face_scan_module, "scan_folder", slow_scan)

    res_faces = client.post(f"/v1/libraries/{lib_id}/scans", json={"type": "faces"})
    assert res_faces.status_code == 202
    assert started.wait(timeout=30)

    # Same type: refused while a faces scan is active.
    res_faces2 = client.post(f"/v1/libraries/{lib_id}/scans", json={"type": "faces"})
    assert res_faces2.json()["id"] == res_faces.json()["id"]

    res_dedupe = client.post(f"/v1/libraries/{lib_id}/scans", json={"type": "dedupe"})
    assert res_dedupe.status_code == 202
    time.sleep(0.3)
    assert client.get(f"/v1/libraries/{lib_id}/scans/{res_dedupe.json()['id']}").json()["state"] == "queued"

    block.set()
    faces_snap = _wait_job(client, lib_id, res_faces.json()["id"])
    assert faces_snap["state"] == "succeeded"
    dedupe_snap = _wait_job(client, lib_id, res_dedupe.json()["id"])
    assert dedupe_snap["state"] == "succeeded"
    assert dedupe_snap["result"]["groups"] == 1


def test_unknown_library_returns_404(client):
    res = client.post("/v1/libraries/nope/scans", json={"type": "dedupe"})
    assert res.status_code == 404


def test_unknown_scan_returns_404(client, tmp_path):
    lib_dir = tmp_path / "photos"
    lib_dir.mkdir()
    lib_id = _add_library(client, lib_dir)
    assert client.get(f"/v1/libraries/{lib_id}/scans/nope").status_code == 404


def test_running_scan_is_found_so_a_page_can_follow_it(client, tmp_path, monkeypatch):
    """Duplicates opens on a folder with no check yet and starts one; opened again while it runs,
    it follows that check instead of asking for a second one (which would be refused)."""
    lib_dir = tmp_path / "photos"
    lib_dir.mkdir()
    _make_dup_library(lib_dir)
    lib_id = _add_library(client, lib_dir)
    assert client.get(f"/v1/libraries/{lib_id}/scans/running?type=dedupe").status_code == 404

    import threading
    import mediamind.api.routes.scans as scans_module
    import mediamind.core.dedupe as dedupe_module
    block = threading.Event()
    original_find = dedupe_module.find_duplicates
    monkeypatch.setattr(scans_module, "find_duplicates", lambda *a, **k: (block.wait(5), original_find(*a, **k))[1])

    started = client.post(f"/v1/libraries/{lib_id}/scans", json={"type": "dedupe"}).json()
    import time; time.sleep(0.05)
    running = client.get(f"/v1/libraries/{lib_id}/scans/running?type=dedupe")
    assert running.status_code == 200 and running.json()["id"] == started["id"]
    assert client.get(f"/v1/libraries/{lib_id}/scans/running?type=faces").status_code == 404
    block.set()
    _wait_job(client, lib_id, started["id"])
    assert client.get(f"/v1/libraries/{lib_id}/scans/running?type=dedupe").status_code == 404


def test_duplicates_say_whether_a_folder_was_part_of_the_last_check(client, tmp_path):
    """A subfolder made after the folder's last duplicate check has never been checked: the
    page checks it instead of showing the old result, which can't know its files."""
    lib_dir = tmp_path / "photos"
    lib_dir.mkdir()
    _make_dup_library(lib_dir)
    lib_id = _add_library(client, lib_dir)
    job = client.post(f"/v1/libraries/{lib_id}/scans", json={"type": "dedupe"}).json()
    _wait_job(client, lib_id, job["id"])

    (lib_dir / "later").mkdir()
    (lib_dir / "later" / "x.jpg").write_bytes((lib_dir / "a.jpg").read_bytes())
    assert client.get(f"/v1/libraries/{lib_id}/duplicates").json()["checked_here"] is True
    assert client.get(f"/v1/libraries/{lib_id}/duplicates?under=later").json()["checked_here"] is False
