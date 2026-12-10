"""The expensive work each scan does on the app-wide index: none of it twice."""

import collections
import shutil

import cv2
import numpy as np
from PIL import Image

from mediamind.core import dedupe, hashing, video_signature
from mediamind.core.faces.scan import make_face_scan_runner
from mediamind.core.libraries import LibraryRegistry
from mediamind.core.scanner import scan_folder
from mediamind.providers.fake import FakeColorProvider
from mediamind.store.db import open_library_db


class _Ctx:
    job_id = "audit"

    def cancelled(self):
        return False

    def report_progress(self, *args, **kwargs):
        pass


def test_nothing_is_read_searched_or_fingerprinted_twice(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_INDEX", "unified")
    work = collections.Counter()

    def counted(owner, name, label):
        real = getattr(owner, name)

        def call(*args, **kwargs):
            work[label] += 1
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, name, call)

    for module in (hashing, dedupe):
        for name in ("hash_file", "hash_bytes", "sampled_hash"):
            if hasattr(module, name):
                counted(module, name, "read")
    counted(video_signature, "compute", "fingerprint")
    counted(FakeColorProvider, "get_faces", "search")

    inner = tmp_path / "top" / "inner"
    inner.mkdir(parents=True)
    rng = np.random.default_rng(5)
    for i, colour in enumerate([(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0)]):
        Image.new("RGB", (64 + i, 64), colour).save(inner / f"p{i}.png")
    out = cv2.VideoWriter(str(inner / "v.mp4"), cv2.VideoWriter_fourcc(*"mp4v"), 10, (64, 64))
    for _ in range(30):
        out.write(rng.integers(0, 255, (64, 64, 3), dtype=np.uint8))
    out.release()
    registry = LibraryRegistry()
    registry.add(inner)
    registry.add(inner.parent)

    def scans(root):
        work.clear()
        make_face_scan_runner(root, FakeColorProvider, "fake-color", pending_for_named=True)(_Ctx())
        faces = dict(work)
        work.clear()
        conn = open_library_db(root)
        dedupe.find_duplicates(list(scan_folder(root)), conn=conn, library_root=root)
        conn.close()
        return faces, dict(work)

    assert scans(inner) == ({"read": 5, "search": 7}, {"fingerprint": 1})
    assert scans(inner) == ({}, {})
    assert scans(inner.parent) == ({}, {})
    shutil.move(inner / "p0.png", inner.parent / "moved.png")  # outside the app
    assert scans(inner.parent) == ({"read": 1}, {})
