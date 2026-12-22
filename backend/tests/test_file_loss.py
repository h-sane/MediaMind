"""Nothing the engine moves or deletes may be lost: each test is a way a file once could be."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

import pytest
from PIL import Image, ImageDraw

from mediamind.api.routes import duplicates as dup_routes
from mediamind.api.routes import inbox
from mediamind.core import dedupe, fsops, placement, safety
from mediamind.core.scanner import scan_folder
from mediamind.store.db import open_library_db
from conftest import insert


def _file(path, text="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_file_arriving_during_a_cross_drive_folder_move_is_kept(tmp_path, monkeypatch):
    album = tmp_path / "src" / "album"
    _file(album / "old.jpg")
    (tmp_path / "dst").mkdir()
    monkeypatch.setattr(fsops, "_same_volume", lambda a, b: False)
    real = safety._copy_bytes

    def copy_then_arrive(src, dst, *a, **k):
        out = real(src, dst, *a, **k)
        _file(album / "late.jpg", "new")
        return out

    monkeypatch.setattr(safety, "_copy_bytes", copy_then_arrive)
    target = fsops.move_one(album, tmp_path / "dst")
    assert (album / "late.jpg").read_text() == "new"
    assert (target / "old.jpg").exists() and not (album / "old.jpg").exists()


@pytest.mark.parametrize("mover", ["execute", "move_one"])
def test_failed_copy_leaves_no_half_file(tmp_path, monkeypatch, mover):
    src = _file(tmp_path / "src" / "video.mp4", "A" * 1000)
    dst = tmp_path / "dst"
    dst.mkdir()
    monkeypatch.setattr(safety, "_same_volume", lambda a, b: False)
    monkeypatch.setattr(fsops, "_same_volume", lambda a, b: False)

    def half(_src, target, *a, **k):
        open(target, "w").write("A" * 500)
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(safety, "_copy_bytes", half)
    monkeypatch.setattr(shutil, "copy2", half)
    if mover == "execute":
        assert safety.execute([safety.FileOp(src, dst, "move")]).errors
    else:
        with pytest.raises(OSError):
            fsops.move_one(src, dst)
    assert src.read_text() == "A" * 1000
    assert list(dst.iterdir()) == []


def test_source_changing_while_copied_is_not_deleted(tmp_path, monkeypatch):
    src = _file(tmp_path / "src" / "download.mp4", "part")
    (tmp_path / "dst").mkdir()
    monkeypatch.setattr(fsops, "_same_volume", lambda a, b: False)
    real = safety._copy_bytes

    def grows(s, d, *a, **k):
        out = real(s, d, *a, **k)
        src.write_text("part and the rest")
        return out

    monkeypatch.setattr(safety, "_copy_bytes", grows)
    with pytest.raises(OSError):
        fsops.move_one(src, tmp_path / "dst")
    assert src.read_text() == "part and the rest"


def test_no_recycle_bin_means_nothing_is_deleted(tmp_path, monkeypatch):
    f = _file(tmp_path / "a.jpg")
    monkeypatch.setattr(fsops, "recycle_bin_supported", lambda p: False)
    report = fsops.delete_entries([f], permanent=False)
    assert f.exists() and len(report.errors) == 1


def test_flat_pictures_are_not_look_alikes(tmp_path):
    Image.new("RGB", (400, 400), "black").save(tmp_path / "night.png")
    Image.new("RGB", (400, 400), "white").save(tmp_path / "blank_page.png")
    assert dedupe.find_duplicates(list(scan_folder(tmp_path))) == []


def _scene(path, size=(400, 400)):
    img = Image.new("RGB", (400, 400), "white")
    draw = ImageDraw.Draw(img)
    draw.ellipse([40, 60, 220, 240], fill="red")
    draw.rectangle([200, 220, 380, 390], fill="blue")
    img.resize(size).save(path)
    return path


def test_resized_copy_is_still_a_look_alike(tmp_path):
    _scene(tmp_path / "a.png")
    _scene(tmp_path / "b.png", (200, 200))
    assert len(dedupe.find_duplicates(list(scan_folder(tmp_path)))) == 1


def test_lookalike_removal_rechecks_the_other_picture(tmp_path):
    arrived, other = _scene(tmp_path / "new.png"), _scene(tmp_path / "old.png", (200, 200))
    row = {"path": str(arrived), "other_path": str(other), "kind": "lookalike",
           "content_hash": inbox.hash_file(arrived), "size": arrived.stat().st_size}
    assert inbox._why_not_removable(row, "new") is None
    Image.new("RGB", (200, 200), "green").save(other)
    assert inbox._why_not_removable(row, "new") is not None


def test_duplicate_delete_skips_a_file_changed_since_the_check(tmp_path):
    root = tmp_path / "lib"
    f = _file(root / "a.jpg", "reviewed")
    st = f.stat()
    conn = open_library_db(root)
    insert(conn, "INSERT INTO scans (id, type, state) VALUES ('s', 'dedupe', 'done')")
    insert(conn, "INSERT INTO duplicate_groups (id, scan_id, match) VALUES (1, 's', 'exact')")
    insert(conn, "INSERT INTO duplicate_members (id, group_id, path, size, mtime, resolution) "
                 "VALUES (7, 1, 'a.jpg', ?, ?, 'trash')", (st.st_size, st.st_mtime))
    conn.commit()
    conn.close()
    f.write_text("a different picture saved under the same name")
    report, skipped, entries, attempted = dup_routes._run_trash(root, [7], ["a.jpg"], False, True)
    assert f.exists() and skipped == [7] and attempted == [] and "changed" in entries[0].error


def test_changed_inbox_file_is_not_treated_as_already_there(tmp_path):
    src = _file(tmp_path / "inbox" / "p.jpg", "aaaa")
    named = placement.NamedFile("l", src.parent, 1, "p.jpg", {}, size=4, content_hash=inbox.hash_file(src))
    assert placement.unchanged(named)
    src.write_text("bbbb")
    assert not placement.unchanged(named)


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are a Windows feature")
def test_scan_does_not_follow_a_junction(tmp_path):
    outside = _scene(_file(tmp_path / "outside" / "keep.txt").parent / "o.png").parent
    lib = tmp_path / "lib"
    _scene(_file(lib / "x.txt").parent / "mine.png")
    subprocess.run(["cmd", "/c", "mklink", "/J", str(lib / "link"), str(outside)], check=True, capture_output=True)
    try:
        names = {f.path.name for f in scan_folder(lib)}
        assert "mine.png" in names and "o.png" not in names
    finally:
        os.rmdir(lib / "link")
