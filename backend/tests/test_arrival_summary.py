"""The one notification about new files, copies shown only once they can be confirmed, and the repair."""

from __future__ import annotations

import shutil
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from mediamind.api.app import create_app
from mediamind.core import arrivals
from mediamind.core.arrival_repair import clean
from mediamind.core.arrival_summary import ArrivalSummary
from mediamind.core.ingest import ingest_path
from mediamind.store import duplicates as duplicates_store
from mediamind.store import fingerprints, inbox_writes
from mediamind.store import global_people as gp_store
from mediamind.store.db import open_library_db


def test_one_summary_after_the_quiet_time(tmp_path):
    now = [1000.0]
    s = ArrivalSummary(tmp_path / "s.json", quiet=1800, clock=lambda: now[0])
    assert not s.due()
    s.add({"a.jpg": 2, "b.jpg": 0}, {"b.jpg": ["a.jpg", "lib"]})
    now[0] += 1700
    s.add({"c.mp4": 3}, {"c.mp4": ["gone.mp4", "lib"]})  # more arrives: the wait starts again
    now[0] += 1700
    assert not s.due()
    s.touch()  # a download is still going
    now[0] += 1799
    assert not s.due()
    s = ArrivalSummary(tmp_path / "s.json", quiet=1800, clock=lambda: now[0])  # the app restarted
    now[0] += 2
    assert s.due()
    assert s.take(lambda other, lib: other == "a.jpg") == {"new": 3, "faces": 5, "duplicates": 1}
    assert not s.due()


def test_a_file_read_twice_is_counted_once(tmp_path):
    s = ArrivalSummary(tmp_path / "s.json", quiet=0)
    s.add({"a.jpg": 1}, {})
    s.add({"a.jpg": 1}, {})
    assert s.take(lambda *_: True)["new"] == 1


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    with TestClient(create_app()) as c:
        c.app.state.watcher.stop()
        yield c


def _picture(path: Path, seed: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    px = np.random.default_rng(seed).integers(0, 255, (96, 96, 3), dtype=np.uint8)
    Image.fromarray(px).save(path)
    return path


def _index(root: Path, *paths: Path) -> None:
    conn = open_library_db(root)
    for p in paths:
        ingest_path(conn, root, p, warm_thumbnail=False)
    conn.close()
    fingerprints.flush()


def _register(client, root: Path) -> str:
    root.mkdir(parents=True, exist_ok=True)
    return client.post("/v1/libraries", json={"path": str(root)}).json()["id"]


def test_a_copy_of_a_file_on_a_drive_that_is_away_shows_only_once_the_drive_is_back(client, tmp_path, monkeypatch):
    far, inbox = tmp_path / "far", tmp_path / "inbox"
    _register(client, far)
    inbox_id = _register(client, inbox)
    _index(far, _picture(far / "old.png", 1))
    new = Path(shutil.copy(far / "old.png", inbox / "new.png"))
    _index(inbox, new)

    away = {str(far)}
    probe = lambda root: str(Path(root).resolve()) not in {str(Path(p).resolve()) for p in away}
    monkeypatch.setattr(arrivals, "is_root_reachable", probe)
    res = arrivals.run_batch(client.app.state.registry, inbox_id, [str(new)], None)
    assert res["copies"] == 0 and res["copies_elsewhere"] == 0  # matched and kept, not announced
    assert client.get("/v1/inbox").json()["copies"] == []

    away.clear()  # the drive is plugged in
    assert [c["path"] for c in client.get("/v1/inbox").json()["copies"]] == [str(new)]

    (far / "old.png").unlink()  # it had been deleted elsewhere meanwhile
    assert client.get("/v1/inbox").json()["copies"] == []


def test_a_match_about_an_older_version_of_the_file_is_replaced(client, tmp_path):
    inbox = tmp_path / "inbox"
    inbox_id = _register(client, inbox)
    _index(inbox, _picture(inbox / "old.png", 1))
    new = _picture(inbox / "new.png", 2)
    gp = gp_store.open_global_db()
    inbox_writes.add_arrival_copy(gp, "exact", inbox_id, str(new), "hash-of-a-half-file", 10, str(inbox / "other.png"), inbox_id, "inbox", 1.0)
    gp.commit()
    shutil.copy(inbox / "old.png", new)
    _index(inbox, new)
    arrivals.run_batch(client.app.state.registry, inbox_id, [str(new)], None)
    rows = gp.execute("SELECT other_path, resolved FROM arrival_copies WHERE path = ? ORDER BY id", (str(new),)).fetchall()
    gp.close()
    assert [(Path(r[0]).name, r[1]) for r in rows] == [("other.png", "stale"), ("old.png", None)]


def test_clean_drops_false_matches_and_lists_the_real_one(client, tmp_path):
    inbox = tmp_path / "inbox"
    inbox_id = _register(client, inbox)
    a = _picture(inbox / "a.png", 1)
    b = Path(shutil.copy(a, inbox / "b.png"))
    c, d = _picture(inbox / "c.png", 3), _picture(inbox / "d.png", 4)
    _index(inbox, a, b, c, d)
    gp = gp_store.open_global_db()
    add = lambda path, size, other: inbox_writes.add_arrival_copy(gp, "exact", inbox_id, str(path), "h", size, str(other), inbox_id, "inbox", 1.0)
    add(b, b.stat().st_size, a)  # real
    add(c, 0, a)  # matched while empty
    add(d, d.stat().st_size - 5, a)  # matched while downloading
    gp.commit()
    registry = client.app.state.registry

    preview = clean(registry, dry_run=True)
    assert (preview["matched_while_empty"], preview["matched_while_downloading"], preview["real_copies_added_to_duplicates"]) == (1, 1, 1)
    assert gp.execute("SELECT COUNT(*) FROM arrival_copies WHERE resolved IS NULL").fetchone()[0] == 3

    clean(registry, dry_run=False)
    assert [Path(r[0]).name for r in gp.execute("SELECT path FROM arrival_copies WHERE resolved IS NULL")] == ["b.png"]
    conn = open_library_db(inbox)
    scan = duplicates_store.load_scan(conn)
    assert sorted(sorted(m.path for m in g.files) for g in scan.groups) == [["a.png", "b.png"]]
    conn.close()
    assert clean(registry, dry_run=False)["real_copies_added_to_duplicates"] == 0  # safe to run again
    gp.close()
