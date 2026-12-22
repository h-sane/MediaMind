"""GIFs are media like pictures and videos: listed in Who's who, scanned for faces, compared for
copies, and a "GIF" a chat app saved as an MP4 is read as the video it is.

The maintainer, 2026-12-22: three GIFs in a watched folder were in no list and never scanned."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from mediamind.core import ingest, loaders, placement
from mediamind.core.dedupe import find_duplicates
from mediamind.core.faces import engine, rescan
from mediamind.core.scanner import KIND_GIF, KIND_VIDEO, ScannedFile, kind_of, scan_folder
from mediamind.providers.fake import FakeColorProvider
from mediamind.store import db
from mediamind.store.db import open_library_db
from test_rescan_faces import PROVIDER, ctx, listed, scanned


def make_gif(path: Path, colours=((255, 0, 0), (0, 255, 0))) -> Path:
    frames = [Image.new("RGB", (64, 64), c) for c in colours]
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=100, loop=0)
    return path


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "LOCK_WAITS", (0, 0))
    folder = tmp_path / "pictures"
    folder.mkdir()
    return folder


def test_a_gif_is_media_of_its_own_kind(root):
    make_gif(root / "loop.gif")
    assert kind_of(root / "loop.gif") == KIND_GIF
    assert [f.kind for f in scan_folder(root)] == [KIND_GIF]


def test_a_gif_never_scanned_is_listed_and_counted(root):
    make_gif(root / "loop.gif")
    conn = open_library_db(root)
    try:
        ingest.ingest_file(conn, root, scanned(root / "loop.gif"), provider=None, provider_id=None, warm_thumbnail=False)
        assert placement.file_stats(conn)["total"] == 1
    finally:
        conn.close()
    assert listed(root)["loop.gif"]["scanned"] is False


def test_scanning_a_gif_finds_its_faces_and_it_leaves_the_list(root):
    make_gif(root / "loop.gif")
    conn = open_library_db(root)
    try:
        ingest.ingest_file(conn, root, scanned(root / "loop.gif"), provider=None, provider_id=None, warm_thumbnail=False)
    finally:
        conn.close()
    out = rescan.make_rescan_runner(root, ["loop.gif"], FakeColorProvider, PROVIDER)(ctx())
    assert out["found"] == 1 and out["faces"] >= 1
    assert listed(root) == {}


def test_a_gif_that_is_really_a_video_is_a_video(root):
    chat = root / "chat.gif"
    chat.write_bytes(b"\x00\x00\x00\x20ftypisom" + bytes(64))  # an MP4 under a .gif name
    assert kind_of(chat) == KIND_VIDEO
    assert kind_of(root / "missing.gif") == KIND_GIF


def test_the_gif_loader_reads_a_video_it_is_handed(root, monkeypatch):
    chat = root / "chat.gif"
    chat.write_bytes(b"\x00\x00\x00\x20ftypisom" + bytes(64))
    frame = np.zeros((8, 8, 3), np.uint8)
    monkeypatch.setattr(loaders, "sample_video_frames", lambda path, n, opens=None: iter([frame]))
    assert len(list(loaders.sample_gif_frames(chat, 4))) == 1
    got = engine.extract_file_faces(ScannedFile(chat, KIND_GIF, chat.stat().st_size, 0.0), FakeColorProvider())
    assert got.decoded_ok


def test_identical_gifs_are_duplicates(root):
    make_gif(root / "a.gif")
    (root / "b.gif").write_bytes((root / "a.gif").read_bytes())
    make_gif(root / "other.gif", colours=((0, 0, 255), (255, 255, 0)))
    groups = find_duplicates(list(scan_folder(root)))
    assert [{f.path.name for f in g.files} for g in groups] == [{"a.gif", "b.gif"}]


def test_a_gif_arriving_is_scanned_for_faces_at_once(root):
    make_gif(root / "new.gif")
    conn = open_library_db(root)
    try:
        ingest.ingest_file(conn, root, scanned(root / "new.gif"), provider=FakeColorProvider(), provider_id=PROVIDER,
                           warm_thumbnail=False)
        assert conn.execute("SELECT COUNT(*) FROM faces").fetchone()[0] >= 1
    finally:
        conn.close()
    assert listed(root) == {}
