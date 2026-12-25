"""The expensive work of a scan, none of it twice: for the same folder and for files renamed outside
the app in both kinds of index, and for a folder inside or around one already scanned in the one
index. Folder indexes do not share work."""

import builtins
import collections
import io
import os
import shutil
from pathlib import Path

import av
import cv2
import numpy as np
import pytest
from PIL import Image

from mediamind.core import dedupe, hashing, loaders, video_signature
from mediamind.core.faces.scan import make_face_scan_runner
from mediamind.core.libraries import LibraryRegistry
from mediamind.core.scanner import scan_folder
from mediamind.providers.fake import FakeColorProvider
from mediamind.store.db import open_library_db

from conftest import written_long_ago

_MEDIA = {".png", ".jpg", ".mp4", ".heic"}


class _Ctx:
    job_id = "audit"

    def cancelled(self):
        return False

    def report_progress(self, *args, **kwargs):
        pass


def _video(path: Path, frames: int) -> None:
    """A picture that changes steadily, so a longer video starts exactly like a shorter one."""
    out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 10, (64, 64))
    rng = np.random.default_rng(7)
    blocks = rng.integers(0, 255, (40, 8, 8), dtype=np.uint8)
    for n in range(frames):
        grey = cv2.resize(blocks[n // 10], (64, 64), interpolation=cv2.INTER_NEAREST)
        out.write(cv2.cvtColor(grey, cv2.COLOR_GRAY2BGR))
    out.release()


@pytest.fixture
def work(tmp_path, monkeypatch):
    """Counts every open of a media file under tmp_path, and every face search and fingerprint."""
    seen = collections.Counter()
    top = str(tmp_path)

    def note(path):
        text = str(path)
        if text.startswith(top) and Path(text).suffix.lower() in _MEDIA:
            seen[Path(text).name] += 1

    def counting(owner, name, record):
        real = getattr(owner, name)

        def call(*args, **kwargs):
            record(args)
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, name, call)

    reading = lambda a: note(a[0]) if len(a) < 2 or "w" not in str(a[1]) else None  # noqa: E731
    counting(builtins, "open", reading)
    counting(io, "open", reading)
    counting(av, "open", lambda a: note(a[0]))
    counting(cv2, "VideoCapture", lambda a: note(a[0]))
    counting(cv2, "imread", lambda a: note(a[0]))
    counting(loaders, "open_shared", lambda a: note(a[0]))
    counting(FakeColorProvider, "get_faces", lambda a: seen.update(["face search"]))
    return seen


@pytest.fixture(params=["folders", "unified"])
def library(request, tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_INDEX", request.param)
    # Small videos here stand for the large ones: sampled by the face scan, read whole for copies.
    monkeypatch.setattr(hashing, "SAMPLED_MIN_BYTES", 1024)
    inner = tmp_path / "top" / "inner"
    inner.mkdir(parents=True)
    for i, colour in enumerate([(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0)]):
        Image.new("RGB", (64 + i, 64), colour).save(inner / f"p{i}.png")
    shutil.copy2(inner / "p1.png", inner / "p1 copy.png")
    _video(inner / "short.mp4", 100)
    _video(inner / "long.mp4", 300)
    shutil.copy2(inner / "short.mp4", inner / "short copy.mp4")
    (inner / "broken.jpg").write_bytes(b"not a picture")
    written_long_ago(inner)
    registry = LibraryRegistry()
    registry.add(inner)
    registry.add(inner.parent)
    return inner


def _faces(root):
    make_face_scan_runner(root, FakeColorProvider, "fake-color", pending_for_named=True)(_Ctx())


def _duplicates(root):
    conn = open_library_db(root)
    groups = dedupe.find_duplicates(list(scan_folder(root)), conn=conn, library_root=root)
    conn.close()
    return sorted(sorted(f.path.name for f in g.files) for g in groups)


SCANS = {"face scan first": (_faces, _duplicates), "duplicates first": (_duplicates, _faces)}


@pytest.mark.parametrize("order", SCANS)
@pytest.mark.parametrize("first", ["inner", "outer"])
def test_nothing_is_read_searched_or_fingerprinted_twice(library, work, order, first):
    shared = os.environ["MEDIAMIND_INDEX"] == "unified"
    inner, outer = library, library.parent
    start, other = (inner, outer) if first == "inner" else (outer, inner)

    def scan(root):
        work.clear()
        found = {}
        for step in SCANS[order]:
            found[step] = step(root)
        return found[_duplicates]

    def again():
        work.pop("broken.jpg", None)  # one retry in each folder, then never until it changes
        return dict(work)

    groups = scan(start)
    scan(start)  # a second run: broken.jpg gets its one retry
    for root in (start, other) if shared else (start,):
        assert scan(root) == groups
        assert again() == {}, f"read again in {root.name}"
    scan(start)
    assert dict(work) == {}


def test_a_folder_renamed_outside_the_app_is_not_read_again(library, work):
    inner, outer = library, library.parent
    for _ in range(2):
        _faces(outer), _duplicates(outer)
    inner.rename(outer / "renamed")
    work.clear()
    _faces(outer), _duplicates(outer)
    work.pop("broken.jpg", None)  # at its new path it is a file not tried yet
    assert dict(work) == {}


def test_a_changed_file_is_read_again(library, work):
    _faces(library), _duplicates(library)
    Image.new("RGB", (90, 90), (9, 9, 9)).save(library / "p0.png")
    work.clear()
    _faces(library), _duplicates(library)
    assert work["p0.png"] and set(work) - {"broken.jpg"} == {"p0.png", "face search"}


def test_an_iphone_picture_is_read_once(library, work):
    pillow_heif = pytest.importorskip("pillow_heif")
    pillow_heif.register_heif_opener()
    Image.new("RGB", (64, 64), (1, 2, 3)).save(library / "phone.heic")
    _duplicates(library)
    work.clear()
    _duplicates(library)
    assert not work["phone.heic"]
    conn = open_library_db(library)
    assert len(conn.execute("SELECT phash FROM files WHERE path = 'phone.heic'").fetchone()[0]) == 16
    conn.close()


def test_files_moved_to_another_folder_in_the_app_are_not_read_again(library, work, tmp_path):
    from mediamind.core.reindex import reindex_moved

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    registry = LibraryRegistry()
    registry.add(elsewhere)
    for _ in range(2):
        _faces(library), _duplicates(library)
    names = [p.name for p in library.iterdir() if p.is_file() and p.name != "broken.jpg"]
    pairs = [(str(library / n), str(elsewhere / n)) for n in names]
    for source, destination in pairs:
        shutil.move(source, destination)
    reindex_moved(registry, pairs)
    work.clear()
    _faces(elsewhere), _duplicates(elsewhere)
    assert dict(work) == {}


def test_an_older_engine_cannot_leave_a_stale_full_hash(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_INDEX", "folders")  # the older engine only knows folder indexes
    conn = open_library_db(tmp_path)
    conn.execute("INSERT INTO files (path, kind, size, mtime, content_hash, full_hash, width, height)"
                 " VALUES ('v.mp4', 'video', 10, 1.0, 's1:a', 'whole', 4, 3)")
    conn.execute("UPDATE files SET size = 11, mtime = 2.0, content_hash = 's1:b'")  # what it writes
    assert tuple(conn.execute("SELECT full_hash, width, height FROM files").fetchone()) == (None, None, None)
    conn.close()
