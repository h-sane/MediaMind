"""Every move keeps a record that survives a stop midway, and Undo can always go on."""

from __future__ import annotations

import csv
import json
import sqlite3
import time
from types import SimpleNamespace

import imagehash
import pytest

from mediamind.core import dedupe, folder_faces, fsops, journal, oplog, safety
from mediamind.core.scanner import scan_folder
from mediamind.store.db import open_db


def _file(path, text="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.fixture(autouse=True)
def app_data(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    journal.configure(tmp_path / "journals")
    yield
    journal.configure(None)


def test_a_batch_that_stops_midway_keeps_its_record_and_journal(tmp_path):
    files = [_file(tmp_path / "in" / f"{i}.jpg") for i in range(3)]
    (tmp_path / "out").mkdir()

    def stop(done, total):
        if done == 2:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        safety.execute([safety.FileOp(f, tmp_path / "out") for f in files], tmp_path / "m.csv", on_progress=stop)
    rows = list(csv.DictReader(open(tmp_path / "m.csv", encoding="utf-8")))
    assert [r["action"] for r in rows] == ["moved", "moved"]
    assert len(list((tmp_path / "journals").glob("*.json"))) == 1
    assert journal.resume_pending() == 1
    assert (tmp_path / "out" / "2.jpg").exists() and not list((tmp_path / "journals").glob("*.json"))


def test_resume_waits_for_a_drive_that_is_away(tmp_path, monkeypatch):
    away = tmp_path / "unplugged"
    op = {"source": str(away / "a" / "x.jpg"), "dest_folder": str(tmp_path / "out"), "mode": "move"}
    (tmp_path / "journals").mkdir()
    (tmp_path / "journals" / "j.json").write_text(json.dumps({"ops": [op]}))
    monkeypatch.setattr(journal, "_drive_there", lambda p: not str(p).startswith(str(away)))
    journal.resume_pending()
    assert json.loads((tmp_path / "journals" / "j.json").read_text())["ops"] == [op]


def test_undo_gives_the_old_name_back(tmp_path):
    source = _file(tmp_path / "a" / "photo.jpg", "mine")
    _file(tmp_path / "b" / "photo.jpg", "theirs")
    fsops.move_entries([source], tmp_path / "b")
    assert oplog.undo_last().ok
    assert source.read_text() == "mine"


def test_a_lost_file_does_not_block_older_undos(tmp_path):
    (tmp_path / "b").mkdir()
    first, second = _file(tmp_path / "a" / "1.jpg"), _file(tmp_path / "a" / "2.jpg")
    fsops.move_entries([first], tmp_path / "b")
    fsops.move_entries([second], tmp_path / "b")
    (tmp_path / "b" / "2.jpg").unlink()
    assert not oplog.undo_last().ok
    assert oplog.undo_last().ok and first.exists()


def test_a_change_of_capitals_is_a_rename(tmp_path):
    renamed = fsops.rename(_file(tmp_path / "img.jpg"), "IMG.jpg")
    assert [p.name for p in tmp_path.iterdir() if p.suffix == ".jpg"] == [renamed.name] == ["IMG.jpg"]


def test_a_series_is_not_chained_into_one_set(tmp_path, monkeypatch):
    # Hashes 4 bits apart in a row: neighbours look alike, the ends (8 apart) do not.
    base = 0x0F0F0F0F0F0F0F0F
    hashes = {"a.jpg": base, "b.jpg": base ^ 0xF, "c.jpg": base ^ 0xFF}
    for name in hashes:
        _file(tmp_path / name, name)
    monkeypatch.setattr(dedupe, "_image_facts",
                        lambda data: (1, 1, imagehash.hex_to_hash(f"{hashes[data.decode()]:016x}")))
    groups = dedupe.find_duplicates(list(scan_folder(tmp_path)))
    assert [len(g.files) for g in groups] == [2]


def test_reading_does_not_wait_for_a_writer(tmp_path):
    db = tmp_path / "index.db"
    open_db(db).close()
    writer = sqlite3.connect(db, isolation_level=None)
    writer.execute("BEGIN IMMEDIATE")
    started = time.perf_counter()
    reader = open_db(db)
    reader.execute("SELECT count(*) FROM files").fetchone()
    assert time.perf_counter() - started < 2
    reader.close()
    writer.close()


def test_the_deepest_folder_answers_for_a_path(tmp_path):
    parent, child = tmp_path / "zeta", tmp_path / "zeta" / "alpha"
    libs = [SimpleNamespace(path=str(parent)), SimpleNamespace(path=str(child))]
    registry = SimpleNamespace(list=lambda: libs)
    assert folder_faces._library_for_path(registry, child / "x.jpg") is libs[1]


def test_a_change_of_capitals_can_be_undone_and_redone(tmp_path):
    fsops.rename(_file(tmp_path / "img.jpg"), "IMG.jpg")
    names = lambda: [p.name for p in tmp_path.iterdir() if p.suffix == ".jpg"]
    assert oplog.undo_last().ok and names() == ["img.jpg"]
    assert oplog.redo_last().ok and names() == ["IMG.jpg"]
