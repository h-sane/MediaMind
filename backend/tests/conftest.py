"""Shared fixtures: synthetic media, no ML models required."""

from __future__ import annotations

import os
import re
import tempfile
import time
from pathlib import Path

import pytest
from PIL import Image

from mediamind.core import whos_who_cache
from mediamind.store import db as store_db
from mediamind.store import fingerprints, scoped
from mediamind.store.unified_views import OF_A_FOLDER


# For the whole run, not just inside a test: a thread that outlives its test would otherwise
# see the user's real app data once the per-test override below is undone.
os.environ["MEDIAMIND_DATA_DIR"] = tempfile.mkdtemp(prefix="mediamind-tests-")


def make_image(path: Path, color: tuple[int, int, int], size: tuple[int, int] = (64, 64)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)
    return path


def written_long_ago(root: Path) -> None:
    """Dates every file under `root` two days back: a new one may still be downloading, so a scan
    looks whether it is whole, and leaves it alone when it is not."""
    then = time.time() - 2 * 24 * 3600
    for f in root.rglob("*") if root.is_dir() else [root]:
        if f.is_file():
            os.utime(f, (then, then))


def make_gif(path: Path, color: tuple[int, int, int], frames: int = 4) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    imgs = [Image.new("RGB", (64, 64), color) for _ in range(frames)]
    imgs[0].save(path, save_all=True, append_images=imgs[1:], duration=100, loop=0)
    return path


@pytest.fixture(autouse=True)
def _no_shared_named_files(monkeypatch):
    """Tests write straight to the index between reads; the app drops the shared answer at a write request."""
    from mediamind.core import placement
    from mediamind.api.routes import notices
    monkeypatch.setattr(placement, "_NAMED_TTL_SECONDS", 0.0)
    monkeypatch.setattr(notices, "WAIT_SECONDS", 30)  # a busy machine is not a slow folder


@pytest.fixture(autouse=True)
def _isolate_app_data(tmp_path_factory, monkeypatch):
    """Point app-data at a throwaway dir for every test. The per-library index
    now lives in app-data (ADR-0004), so without this a test run would write
    real indexes/caches into the user's actual MediaMind data dir. Kept off the
    per-test `tmp_path` so recursive scans of a test library don't see it."""
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path_factory.mktemp("appdata")))
    monkeypatch.setattr(fingerprints, "_buffer", [])  # hashes the test before did not get to write
    monkeypatch.setattr(fingerprints, "_not_before", 0.0)
    # Answers the app of the test before prepares ahead: it would open that test's folders in this one's index.
    with whos_who_cache._lock:
        for timer in (whos_who_cache._warm_timer, whos_who_cache._page_timer):
            if timer is not None:
                timer.cancel()
        for kept in (whos_who_cache._warm, whos_who_cache._asked, whos_who_cache._opened):
            kept.clear()
    if store_db.reads_unified():
        # Short, so a writer waiting for itself fails soon; long enough for a slow machine's disk.
        monkeypatch.setattr(store_db, "BUSY_TIMEOUT_MS", 5000)


RED = (255, 0, 0)
BLUE = (0, 0, 255)
BLACK = (0, 0, 0)


@pytest.fixture
def media_library(tmp_path: Path) -> Path:
    """A folder with: 2 red images, 2 blue images, 1 red GIF, 1 black
    (face-free) image, 1 corrupt jpg, 1 non-media file, 1 nested red image.

    With FakeColorProvider: red media = person A, blue = person B.
    """
    make_image(tmp_path / "red1.jpg", RED)
    make_image(tmp_path / "red2.png", RED)
    make_image(tmp_path / "nested" / "red3.jpg", RED)
    make_image(tmp_path / "blue1.jpg", BLUE)
    make_image(tmp_path / "blue2.jpg", BLUE)
    make_gif(tmp_path / "red.gif", RED)
    make_image(tmp_path / "black.jpg", BLACK)
    (tmp_path / "corrupt.jpg").write_bytes(b"this is not a jpeg")
    (tmp_path / "notes.txt").write_text("not media")
    return tmp_path


def insert(conn, sql: str, params=()):
    """Run a seeding `INSERT INTO t (cols) VALUES (...)` in either index mode.

    In the app-wide index the unqualified table is the folder's read-only view, so the row goes to
    the real table with the folder it belongs to. Returns the cursor, for `lastrowid`."""
    table, columns, values = re.fullmatch(r"INSERT INTO (\w+) \(([^)]*)\)\s*VALUES \((.*)\)", sql.strip()).groups()
    row = dict(zip((c.strip() for c in columns.split(",")),
                   conn.execute(f"SELECT {values}", params).fetchone()))
    home = {}
    if scoped.folder_of(conn):
        if table == "files":
            row |= scoped.place(conn, row["path"])
        elif table == "persons":
            home = {c: row.pop(c) for c in ("membership", "primary_folder_path") if c in row}
        elif table in OF_A_FOLDER:
            row["folder_id"] = conn.folder_id
    cur = conn.execute(f"INSERT INTO main.{table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                       tuple(row.values()))
    if table == "persons" and scoped.folder_of(conn):
        home = {"person_id": cur.lastrowid, "folder_id": conn.folder_id} | home
        conn.execute(f"INSERT INTO main.person_folders ({', '.join(home)}) VALUES ({', '.join('?' * len(home))})",
                     tuple(home.values()))
    return cur
