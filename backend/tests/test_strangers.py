"""People caught in passing: a face nobody named asks nothing and holds no file until it is in three pictures,
and a face the user keeps removing is not asked about again (store/strangers.py)."""

import numpy as np
from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.core import placement
from mediamind.core.faces import teach
from mediamind.store import rejected_faces
from mediamind.store.db import open_library_db
from mediamind.store.embeddings import CachedFace, get_cached_faces, put_cached_faces
from mediamind.store.pending_repeats import open_folded
from mediamind.store.strangers import strangers
from conftest import insert
from test_people_folders import P, _file

SIZE = 64
RNG = np.random.default_rng(3)


def _unit(v):
    return (v / np.linalg.norm(v)).astype(np.float32)


ANA, PASSER, OTHER = (_unit(RNG.normal(size=SIZE)) for _ in range(3))


def _look(of):
    """Another picture of the same person: about 0.7 alike, so never the same picture."""
    return _unit(of + _unit(RNG.normal(size=SIZE)) * 0.65)


def _add(conn, root, rel, *looks):
    """A picture with these faces side by side, all big; what the scan read is kept as a scan keeps it."""
    fid = _file(conn, root, rel)
    boxes = [(float(i * 200), 0.0, float(i * 200 + 100), 100.0) for i in range(len(looks))]
    ids = [insert(conn, "INSERT INTO faces (file_id, provider_id, frame_no, bbox_x1, bbox_y1, bbox_x2, bbox_y2, embedding)"
                        " VALUES (?, ?, 0, ?, ?, ?, ?, ?)", (fid, P, *box, look.tobytes())).lastrowid
           for box, look in zip(boxes, looks)]
    conn.commit()
    put_cached_faces(conn, "h" + rel, P, [CachedFace(0, box, look) for box, look in zip(boxes, looks)])
    return ids


def _with_ana(conn, root, passers):
    """One picture per passer-by, Ana in each. Returns the passers' face ids."""
    pairs = [_add(conn, root, f"{i}.jpg", _look(ANA), look) for i, look in enumerate(passers)]
    teach.add_examples(conn, [ana for ana, _ in pairs], name="Ana")
    conn.commit()
    return [other for _, other in pairs]


def _held(conn, root):
    return {f.path for f in placement._named_files(conn, "lib", root) if f.held}


def _root(tmp_path):
    root = tmp_path / "Inbox"
    root.mkdir()
    return root, open_library_db(root)


def test_a_face_seen_once_holds_nothing_and_one_in_three_pictures_does(tmp_path):
    root, conn = _root(tmp_path)
    _with_ana(conn, root, [_look(PASSER), _look(PASSER), _look(OTHER)])
    assert _held(conn, root) == set()
    _add(conn, root, "alone.jpg", _look(PASSER))  # the third picture of the first one
    assert _held(conn, root) == {"0.jpg", "1.jpg"}
    conn.close()


def test_a_removed_face_leaves_the_count_and_its_likes_are_not_asked_about_again(tmp_path):
    root, conn = _root(tmp_path)
    faces = _with_ana(conn, root, [_look(PASSER) for _ in range(5)])
    assert len(_held(conn, root)) == 5
    rejected_faces.reject_face(conn, faces[0])
    assert _held(conn, root) == set()  # four pictures left, and the user said what they are
    rejected_faces.clear_regions(conn, "h0.jpg", P)  # taken back
    assert len(_held(conn, root)) == 4
    conn.close()


def test_the_count_goes_down_when_what_a_removed_face_looked_like_is_not_known(tmp_path):
    root, conn = _root(tmp_path)
    faces = _with_ana(conn, root, [_look(PASSER) for _ in range(4)])
    conn.execute("DELETE FROM main.embeddings")
    rejected_faces.reject_face(conn, faces[0])
    assert len(_held(conn, root)) == 3
    rejected_faces.reject_face(conn, faces[1])
    assert _held(conn, root) == set()
    conn.close()


def test_one_picture_saved_many_times_is_one_picture(tmp_path):
    root, conn = _root(tmp_path)
    once = _look(PASSER)
    _with_ana(conn, root, [once, once, once, once])
    _add(conn, root, "other.jpg", _look(PASSER))
    assert _held(conn, root) == set()
    conn.close()


def test_a_video_is_one_picture_however_many_frames(tmp_path):
    root, conn = _root(tmp_path)
    faces = _with_ana(conn, root, [_look(PASSER)])
    fid = conn.execute("SELECT file_id FROM faces WHERE id = ?", (faces[0],)).fetchone()[0]
    for frame in (1, 2, 3):
        insert(conn, "INSERT INTO faces (file_id, provider_id, frame_no, bbox_x1, bbox_y1, bbox_x2, bbox_y2, embedding)"
                     " VALUES (?, ?, ?, 200, 0, 300, 100, ?)", (fid, P, frame, _look(PASSER).tobytes()))
    conn.commit()
    assert _held(conn, root) == set()
    conn.close()


def _ask(conn, faces, confidence):
    ana = conn.execute("SELECT id FROM persons WHERE name = 'Ana'").fetchone()[0]
    for face in faces:
        insert(conn, "INSERT INTO pending_matches (face_id, person_id, confidence) VALUES (?, ?, ?)", (face, ana, confidence))
    conn.commit()


def test_is_this_ana_is_asked_until_two_faces_like_it_were_removed(tmp_path):
    root, conn = _root(tmp_path)
    _with_ana(conn, root, [_look(OTHER)])
    asked = [_add(conn, root, f"q{i}.jpg", _look(PASSER))[0] for i in range(4)]
    _ask(conn, asked, 0.36)
    assert len(open_folded(conn)) == 4       # each seen on its own picture, and a guess is a guess
    rejected_faces.reject_face(conn, asked[0])
    assert len(open_folded(conn)) == 3
    rejected_faces.reject_face(conn, asked[1])
    assert len(open_folded(conn)) == 0
    conn.execute("UPDATE main.pending_matches SET confidence = 0.5")  # close to Ana: asked whatever was removed
    conn.commit()
    assert len(open_folded(conn)) == 2
    conn.close()


def test_naming_and_unnaming_is_followed(tmp_path):
    root, conn = _root(tmp_path)
    a, b, c = _with_ana(conn, root, [_look(PASSER) for _ in range(3)])
    assert strangers(conn, [a, b, c]) == set()
    before = conn.execute("SELECT person_id FROM faces WHERE id = ?", (c,)).fetchone()[0]
    teach.add_examples(conn, [c], name="Ben")
    conn.commit()
    assert strangers(conn, [a, b, c]) == {a, b}
    conn.execute("UPDATE main.faces SET person_id = ? WHERE id = ?", (before, c))
    conn.commit()
    assert strangers(conn, [a, b, c]) == set()
    conn.close()


def test_whos_who_lists_a_stranger_as_background_only_beside_someone_named(tmp_path):
    root, conn = _root(tmp_path)
    beside = _with_ana(conn, root, [_look(PASSER)])[0]
    new = _add(conn, root, "new.jpg", _look(OTHER))[0]  # the first picture of someone new
    assert get_cached_faces(conn, "hnew.jpg", P)
    conn.close()
    with TestClient(create_app()) as client:
        lib = client.post("/v1/libraries", json={"path": str(root)}).json()["id"]
        faces = client.get(f"/v1/libraries/{lib}/teach/faces", params={"include_background": True}).json()["faces"]
    background = {f["face_id"]: f["background"] for f in faces}
    assert background[beside] is True
    assert background[new] is False
