"""Old `.mediamind` folders go, and undo still finds the move records they held."""

from __future__ import annotations

from pathlib import Path

import pytest

from mediamind.core.libraries import LibraryRegistry
from mediamind.core.tidy import tidy
from mediamind.store import global_people as gp_store
from mediamind.store.db import open_library_db
from conftest import insert


@pytest.fixture(autouse=True)
def _data(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))


def _old_folder(tmp_path: Path):
    root = tmp_path / "Holidays"
    data = root / ".mediamind"
    (data / "manifests").mkdir(parents=True)
    (data / "thumbs" / "faces").mkdir(parents=True)
    (data / "thumbs" / "faces" / "a.jpg").write_bytes(b"x")
    manifest = data / "manifests" / "20260101-000000_organize.csv"
    manifest.write_text("source,action,destination\n", encoding="utf-8")
    lib = LibraryRegistry().add(root)
    conn = open_library_db(lib.root)
    insert(conn, "INSERT INTO organize_actions (kind, created_at, manifest_path, planned, handled, ok, dry_run, undone)"
                 " VALUES ('organize', 1, ?, 1, 1, 1, 0, 0)", (str(manifest),))
    conn.commit()
    conn.close()
    gp = gp_store.open_global_db()
    gp_store.record_move_action(gp, 1, str(root), 1, False, str(manifest), 1, 0)
    gp.close()
    return lib, data, manifest


def test_dry_run_changes_nothing(tmp_path):
    lib, data, manifest = _old_folder(tmp_path)
    out = tidy(LibraryRegistry(), apply=False)
    assert (out.manifests, out.thumbs) == (1, 1)
    assert manifest.is_file()


def test_apply_moves_records_and_undo_still_finds_them(tmp_path):
    lib, data, manifest = _old_folder(tmp_path)
    out = tidy(LibraryRegistry(), apply=True)
    assert out.removed == 1 and not out.errors
    assert not data.exists()
    conn = open_library_db(lib.root)
    new = Path(conn.execute("SELECT manifest_path FROM organize_actions").fetchone()[0])
    conn.close()
    gp = gp_store.open_global_db()
    undoable = gp_store.latest_undoable_move(gp)
    gp.close()
    assert new.is_file() and ".mediamind" not in new.parts
    assert new.read_text(encoding="utf-8").startswith("source")
    assert undoable is not None and Path(undoable.manifest_path) == new
    assert tidy(LibraryRegistry(), apply=True).folders == 0  # nothing left to do


def test_a_folder_with_other_content_is_left_alone(tmp_path):
    lib, data, manifest = _old_folder(tmp_path)
    (data / "duplicates" / "20260101").mkdir(parents=True)
    (data / "duplicates" / "20260101" / "photo.jpg").write_bytes(b"m")
    out = tidy(LibraryRegistry(), apply=True)
    assert out.blocked == [lib.name]
    assert manifest.is_file() and (data / "duplicates" / "20260101" / "photo.jpg").is_file()
