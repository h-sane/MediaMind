"""A face is shown without opening its file: the scan keeps its picture, by what the file holds."""

from __future__ import annotations

import os
import shutil
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.config import face_thumb_cache_dir
from mediamind.core import face_filler, face_pictures
from mediamind.core.libraries import LibraryRegistry
from mediamind.store.db import open_library_db

from test_no_repeat_work import _faces, library  # noqa: F401  (a fixture)


def _rows(root):
    with closing(open_library_db(root)) as conn:
        return [r[0] for r in conn.execute("SELECT f.id FROM main.faces f JOIN files fi ON fi.id = f.file_id")]


def _no_reading(monkeypatch):
    def read(*args, **kwargs):
        raise AssertionError("a file was opened to show a face")

    monkeypatch.setattr(face_pictures, "decode", read)
    monkeypatch.setattr("mediamind.core.faces.engine.load_video_frames", read)


def test_every_face_a_scan_found_is_shown_with_the_file_gone(library, monkeypatch):  # noqa: F811
    _faces(library)
    faces = _rows(library)
    assert faces
    for file in library.iterdir():
        if file.is_file():
            file.unlink()
    _no_reading(monkeypatch)
    with TestClient(create_app()) as client:
        for root in (library, library.parent):  # the same pictures from the folder around it
            lib = next(l for l in LibraryRegistry().list() if l.path == str(root))
            for face in _rows(root) or []:
                for size in (96, 128, 192):
                    assert client.get(f"/v1/libraries/{lib.id}/faces/{face}/thumbnail?size={size}").status_code == 200
            if root == library:
                assert _rows(root) == faces


def test_asking_for_a_kept_one_opens_nothing_and_the_filler_makes_the_missing(library, monkeypatch):  # noqa: F811
    _faces(library)
    face = _rows(library)[0]
    lib = next(l for l in LibraryRegistry().list() if l.path == str(library))
    shutil.rmtree(face_thumb_cache_dir())
    with TestClient(create_app()) as client:
        url = f"/v1/libraries/{lib.id}/faces/{face}/thumbnail?size=192"
        with monkeypatch.context() as closed:
            _no_reading(closed)
            assert client.get(url + "&cached=true").status_code == 204
        todo = face_filler.missing()
        if os.environ["MEDIAMIND_INDEX"] != "unified":  # no app-wide list to fill from (tests only)
            return
        assert todo
        assert all(face_filler.make(item) for items in todo.values() for item in items)
        assert face_filler.missing() == {}
        _no_reading(monkeypatch)
        assert client.get(url + "&cached=true").status_code == 200
