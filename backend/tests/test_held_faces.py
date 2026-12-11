"""A file of one named person that holds another face the user has to look at is not moved."""

import numpy as np

from mediamind.core import placement
from mediamind.core.faces import teach
from mediamind.core.faces.teach import name_key
from mediamind.store.db import open_library_db
from conftest import insert

P = "fake"


def _face(conn, fid, emb, width, frame=0):
    e = np.asarray(emb, np.float32)
    return insert(conn, "INSERT INTO faces (file_id, provider_id, frame_no, bbox_x1, bbox_y1, bbox_x2, bbox_y2, embedding)"
                        " VALUES (?, ?, ?, 0, 0, ?, 100, ?)", (fid, P, frame, float(width), e.tobytes())).lastrowid


def _file(conn, rel):
    return insert(conn, "INSERT INTO files (path, kind, size, mtime, content_hash, decoded_ok, phash) VALUES (?, 'image', 1, 1, ?, 1, 'ff')",
                  (rel, rel)).lastrowid


def test_a_second_face_that_needs_the_user_holds_the_file(tmp_path):
    root = tmp_path / "Inbox"
    root.mkdir()
    conn = open_library_db(root)
    ana, ben = [1, 0, 0, 0], [0, 1, 0, 0]
    named = []
    for rel in ("alone.jpg", "stranger.jpg", "small.jpg", "again.jpg"):
        fid = _file(conn, rel)
        named.append(_face(conn, fid, ana, 100))
        if rel == "stranger.jpg":
            _face(conn, fid, ben, 100)       # a second person nobody named
        if rel == "small.jpg":
            _face(conn, fid, ben, 30)        # a bystander: too small to count
        if rel == "again.jpg":
            _face(conn, fid, ana, 100, 1)    # Ana in another frame, unmatched: still her
    conn.commit()
    teach.add_examples(conn, named, name="Ana")
    conn.commit()

    files = {f.path: f for f in placement._named_files(conn, "lib", root)}
    conn.close()
    assert {p for p, f in files.items() if f.held} == {"stranger.jpg"}

    moves, _ = placement.classify(list(files.values()), {name_key("Ana"): str(tmp_path / "Ana")}, {})
    assert sorted(m.file.path for m in moves) == ["again.jpg", "alone.jpg", "small.jpg"]
