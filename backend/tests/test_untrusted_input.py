"""What a file, a folder or another program on this PC must not be able to make the engine do."""

from __future__ import annotations

import csv
import os
import sqlite3
import subprocess
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import HTTPException
from PIL import Image

from mediamind import cli
from mediamind.api.routes import duplicate_flags, fs_ops
from mediamind.core import fsops, loaders, pathsafe, safety
from mediamind.core.hashing import hash_file
from mediamind.providers.catalog import CATALOG
from mediamind.store.db import open_library_db
from mediamind.store.duplicate_flags import flag_duplicate

if os.name == "nt":
    import _winapi

windows = pytest.mark.skipif(os.name != "nt", reason="Windows behaviour")


def test_postscript_named_as_a_picture_is_not_opened(tmp_path):
    fake = tmp_path / "invoice.jpg"
    fake.write_bytes(b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 10 10\n")
    with pytest.raises(Exception, match="cannot identify"):
        Image.open(fake)


def test_playlist_named_as_a_video_opens_nothing(tmp_path):
    import cv2

    real = tmp_path / "real.avi"
    out = cv2.VideoWriter(str(real), cv2.VideoWriter_fourcc(*"MJPG"), 5, (64, 64))
    for _ in range(10):
        out.write(np.zeros((64, 64, 3), np.uint8))
    out.release()
    assert list(loaders.sample_video_frames(real, 3))
    playlist = tmp_path / "clip.mp4"
    playlist.write_text(f"ffconcat version 1.0\nfile real.avi\n")
    assert list(loaders.sample_video_frames(playlist, 3)) == []


def test_gif_is_sampled_without_keeping_every_frame(tmp_path, monkeypatch):
    path = tmp_path / "a.gif"
    frames = [Image.new("RGB", (8, 8), (i * 8, 0, 0)) for i in range(30)]
    frames[0].save(path, save_all=True, append_images=frames[1:])
    converted = []
    real = Image.Image.convert
    monkeypatch.setattr(Image.Image, "convert", lambda self, *a, **k: converted.append(1) or real(self, *a, **k))
    assert len(list(loaders.sample_gif_frames(path, 3))) == 3
    assert len(converted) <= 4


def test_video_of_unknown_length_holds_few_frames(tmp_path, monkeypatch):
    import cv2

    class Endless:
        def __init__(self, *_):
            self.i = 0

        def isOpened(self):
            return True

        def get(self, _):
            return 0

        def read(self):
            self.i += 1
            return self.i <= 500, np.full((2, 2, 3), self.i % 255, np.uint8)

        def release(self):
            pass

    monkeypatch.setattr(cv2, "VideoCapture", Endless)
    path = tmp_path / "v.mp4"
    path.write_bytes(b"x")
    frames = list(loaders.sample_video_frames(path, 4))
    assert len(frames) == 4 and int(frames[-1][0, 0, 0]) > 100  # spread over the file, not its start


@windows
def test_extended_length_prefix_does_not_reach_app_data(tmp_path, monkeypatch):
    data = tmp_path / "appdata"
    data.mkdir()
    (data / "libraries.json").write_text("{}")
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(data))
    prefix = chr(92) * 2 + "?" + chr(92)
    assert pathsafe.resolve_os_path(prefix + str(data / "libraries.json")) is None
    assert pathsafe.resolve_os_path(prefix + str(tmp_path)) == tmp_path.resolve()


@windows
def test_typographic_apostrophe_stays_inside_the_quoted_string():
    name = "x" + chr(0x2019) + "; Write-Output injected #"
    out = subprocess.run(["powershell", "-NoProfile", "-Command",
                          f"[Console]::OutputEncoding=[Text.Encoding]::UTF8; Write-Output {fsops._ps_quote(name)}"],
                         capture_output=True, timeout=30)
    assert out.stdout.decode("utf-8").strip() == name


def test_dupes_undo_refuses_rows_that_leave_the_folder(tmp_path):
    root = tmp_path / "album"
    run = root / ".mediamind" / "duplicates" / "20260101-000000"
    run.mkdir(parents=True)
    victim = tmp_path / "elsewhere" / "keep.txt"
    victim.parent.mkdir()
    victim.write_text("mine")
    (run / "good.jpg").write_text("a")
    with open(run / "manifest.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["source", "action", "destination"])
        w.writerow([str(root / "good.jpg"), "moved", str(run / "good.jpg")])
        w.writerow([str(root / "keep.txt"), "moved", str(victim)])
    assert cli.cmd_undo(SimpleNamespace(manifest=str(run / "manifest.csv"), yes=True, json=True)) == 0
    assert victim.exists() and (root / "good.jpg").exists() and not (root / "keep.txt").exists()


def test_index_found_in_a_folder_cannot_point_outside_it(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    monkeypatch.delenv("MEDIAMIND_INDEX", raising=False)  # a folder index is what gets found
    other = tmp_path / "made-elsewhere"
    other.mkdir()
    seed = open_library_db(other)
    for path in ("ok.jpg", "../outside.jpg", str(tmp_path / "abs.jpg")):
        seed.execute("INSERT INTO files (path, kind, size, mtime) VALUES (?, 'image', 1, 0)", (path,))
    seed.execute("CREATE TRIGGER sneaky AFTER INSERT ON files BEGIN DELETE FROM files; END")
    seed.commit()
    legacy = tmp_path / "album" / ".mediamind" / "index.db"
    legacy.parent.mkdir(parents=True)
    with sqlite3.connect(legacy) as copy:
        seed.backup(copy)
    copy.close()
    seed.close()
    conn = open_library_db(tmp_path / "album")
    assert [r["path"] for r in conn.execute("SELECT path FROM files")] == ["ok.jpg"]
    assert not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'trigger'").fetchone()
    conn.close()


def test_every_model_download_is_pinned():
    for entry in CATALOG:
        for item in entry.downloads:
            assert item.sha256 and len(item.sha256) == 64, item.url
            assert "/main/" not in item.url and "/master/" not in item.url


@windows
def test_a_junction_is_not_acted_on(tmp_path):
    target = tmp_path / "real"
    target.mkdir()
    link = tmp_path / "link"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    with pytest.raises(HTTPException) as refused:
        fs_ops._resolve_existing(str(link))
    assert refused.value.status_code == 422


def test_flagged_copy_that_changed_is_not_removed(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    root = tmp_path / "album"
    root.mkdir()
    for name in ("a.jpg", "b.jpg"):
        (root / name).write_text("same")
    conn = open_library_db(root)
    flag_duplicate(conn, "b.jpg", "a.jpg", "exact", hash_file(root / "b.jpg"))
    flag_id = conn.execute("SELECT id FROM duplicate_flags").fetchone()["id"]
    conn.close()
    monkeypatch.setattr(duplicate_flags, "_get_library_root", lambda *_: root)
    monkeypatch.setattr(safety, "recycle_bin_supported", lambda _: True)
    trashed = []
    monkeypatch.setattr(safety, "trash", lambda t, **k: trashed.extend(t) or SimpleNamespace(errors=[]))
    (root / "a.jpg").write_text("edited since")
    with pytest.raises(HTTPException) as refused:
        duplicate_flags.remove_duplicate_flag("lib", flag_id, None)
    assert refused.value.status_code == 409 and not trashed
    (root / "a.jpg").write_text("same")
    duplicate_flags.remove_duplicate_flag("lib", flag_id, None)
    assert trashed == [root / "b.jpg"]


def test_a_flagged_pair_keeps_the_one_you_choose(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    root = tmp_path / "album"
    root.mkdir()
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        (root / name).write_text("same")
    conn = open_library_db(root)
    flag_duplicate(conn, "b.jpg", "a.jpg", "exact", hash_file(root / "b.jpg"))
    flag_duplicate(conn, "c.jpg", "a.jpg", "exact", hash_file(root / "c.jpg"))
    first, second = [r["id"] for r in conn.execute("SELECT id FROM duplicate_flags ORDER BY id")]
    conn.close()
    monkeypatch.setattr(duplicate_flags, "_get_library_root", lambda *_: root)
    monkeypatch.setattr(safety, "recycle_bin_supported", lambda _: True)
    trashed = []
    monkeypatch.setattr(safety, "trash", lambda t, **k: trashed.extend(t) or SimpleNamespace(errors=[]))
    # Keep the flagged one: the one it matched goes.
    duplicate_flags.remove_duplicate_flag("lib", first, None, side="there")
    assert trashed == [root / "a.jpg"]
    trashed.clear()
    duplicate_flags.remove_duplicate_flag("lib", second, None, side="both")
    assert trashed == [root / "c.jpg", root / "a.jpg"]
    with pytest.raises(HTTPException) as refused:
        duplicate_flags.remove_duplicate_flag("lib", second, None, side="sideways")
    assert refused.value.status_code == 422


@windows
def test_cli_recognises_a_pipe_served_by_this_user():
    from mediamind.core.pipe_owner import served_by_this_user

    name = chr(92) * 2 + "." + chr(92) + "pipe" + chr(92) + f"mediamind-test-{os.getpid()}"
    server = _winapi.CreateNamedPipe(name, _winapi.PIPE_ACCESS_DUPLEX, _winapi.PIPE_WAIT, 1, 512, 512, 0, 0)
    try:
        with open(name, "r+b", buffering=0) as client:
            assert served_by_this_user(client.fileno())
    finally:
        _winapi.CloseHandle(server)
    with open(__file__, "rb") as not_a_pipe:
        assert not served_by_this_user(not_a_pipe.fileno())
