"""In the app-wide index, what one folder's scan worked out about a file serves every folder."""

import numpy as np
import pytest

from mediamind.core.libraries import LibraryRegistry
from mediamind.store.db import open_library_db
from mediamind.store.duplicates import cached_video_signature, store_video_signatures
from mediamind.store.embeddings import CachedFace, get_cached_faces, put_cached_faces


@pytest.mark.parametrize("first", ["inner", "outer"])
def test_faces_and_fingerprints_found_in_one_folder_are_known_in_the_other(tmp_path, monkeypatch, first):
    monkeypatch.setenv("MEDIAMIND_INDEX", "unified")
    inner = tmp_path / "top" / "inner"
    inner.mkdir(parents=True)
    registry = LibraryRegistry()
    registry.add(inner)
    registry.add(inner.parent)
    paths = {"inner": (inner, "a.mp4"), "outer": (inner.parent, "inner/a.mp4")}
    writer, reader = paths.pop(first), next(iter(paths.values()))

    face = CachedFace(frame_no=0, bbox=(0, 0, 8, 8), embedding=np.ones(3, dtype=np.float32))
    conn = open_library_db(writer[0])
    put_cached_faces(conn, "hash", "p", [face])
    store_video_signatures(conn, [(writer[1], 5, 7.0, "print")])
    conn.close()

    conn = open_library_db(reader[0])
    assert len(get_cached_faces(conn, "hash", "p")) == 1
    assert cached_video_signature(conn, reader[1], 5, 7.0) == "print"
    assert cached_video_signature(conn, reader[1], 6, 7.0) is None
    put_cached_faces(conn, "hash", "p", [face, face])  # looked again: replaces, never adds to the old one
    conn.close()
    conn = open_library_db(writer[0])
    assert len(get_cached_faces(conn, "hash", "p")) == 2
    conn.close()
