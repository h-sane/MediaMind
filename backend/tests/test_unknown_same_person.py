"""Two "Someone new" groups that may be one person (Suggestions stage 4): merged into one row,
or kept apart and not suggested together again."""

import time

import numpy as np

from mediamind.core import unknown_faces
from mediamind.store import global_people as gp_store
from mediamind.store import pool_writes

P = "fake"


def _vec(cos: float) -> bytes:
    v = np.zeros(8, dtype=np.float32)
    v[0], v[1] = cos, np.sqrt(1 - cos * cos)
    return v.tobytes()


def _faces(gp, start: int, embedding: bytes, n: int = 3) -> None:
    now = time.time()
    pool_writes.add_unknown_faces(gp, [("lib", start + i, P, f"file-{start + i}", embedding, now) for i in range(n)])


def _gp(tmp_path):
    gp = gp_store.open_global_db(tmp_path / "global_people.sqlite3")
    _faces(gp, 100, _vec(1.0))       # Ana
    _faces(gp, 200, _vec(0.5))       # someone who looks a bit like Ana
    v = np.zeros(8, dtype=np.float32)
    v[2] = 1.0
    _faces(gp, 300, v.tobytes())     # Ben, nothing like either
    gp.commit()
    assert unknown_faces.regroup(gp) == 3
    return gp


def _groups(gp):
    return {g["id"]: g for g in unknown_faces.open_groups(gp)}


def test_groups_that_look_alike_are_suggested_and_can_be_merged(tmp_path):
    gp = _gp(tmp_path)
    ana, alike, ben = sorted(_groups(gp))
    pairs = unknown_faces.maybe_same(gp)
    assert [(p["a"], p["b"]) for p in pairs] == [(ana, alike)]
    assert 0.45 < pairs[0]["similarity"] < 0.55
    # Limited to the groups on screen.
    assert unknown_faces.maybe_same(gp, [ana, ben]) == []

    assert unknown_faces.merge_groups(gp, ana, [alike])
    groups = _groups(gp)
    assert set(groups) == {ana, ben}
    assert groups[ana]["file_count"] == 6
    assert unknown_faces.maybe_same(gp) == []
    # The merged group is answered: neither a second merge nor keeping it apart works.
    assert not unknown_faces.merge_groups(gp, ana, [alike])
    assert not unknown_faces.keep_apart(gp, ana, alike)
    # A new face of the second look joins the merged row, not a new one.
    _faces(gp, 400, _vec(0.5), n=1)
    gp.commit()
    assert unknown_faces.regroup(gp) == 0
    assert _groups(gp)[ana]["file_count"] == 7
    gp.close()


def test_kept_apart_is_not_suggested_again(tmp_path):
    gp = _gp(tmp_path)
    ana, alike, _ = sorted(_groups(gp))
    assert unknown_faces.keep_apart(gp, alike, ana)
    assert unknown_faces.maybe_same(gp) == []
    assert set(_groups(gp)) >= {ana, alike}       # both are still asked about
    assert not unknown_faces.keep_apart(gp, ana, ana)
    assert not unknown_faces.merge_groups(gp, ana, [])
    gp.close()


def test_a_face_taken_out_of_the_merged_group_stays_out(tmp_path):
    gp = _gp(tmp_path)
    ana, alike, _ = sorted(_groups(gp))
    assert unknown_faces.drop_face(gp, alike, "lib", 200)
    assert unknown_faces.merge_groups(gp, ana, [alike])
    states = {r["state"] for r in gp.execute("SELECT state FROM unknown_groups")}
    assert f"dropped-from:{ana}" in states and f"dropped-from:{alike}" not in states
    assert _groups(gp)[ana]["file_count"] == 5
    gp.close()
