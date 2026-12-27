"""Which faces nobody named are strangers: someone who was only passing through a picture.

With thousands of pictures most unnamed faces are people caught once in the background. Nobody can
answer for each of them, so such a face neither keeps a file from being moved nor asks anything:
  - nothing suggests who it is: a stranger until the same face is in SEEN_ENOUGH different
    pictures, or as soon as the user has removed a face like it from another one;
  - the sort suggests someone ("Is this Ana?"): still asked, since known people come up once too
    (their other faces have a name by now), unless it is a weak guess (under GOOD_GUESS) and the
    user already removed REMOVED_ENOUGH faces like it.

Nothing is stored and no face is deleted: it is worked out from the faces that are there now. One
the user removes is gone from the count at once, one that turns up again brings the others back.

Two faces are compared once per process. What is like a face is remembered, and only faces added
since are compared again, so an answer costs a look at a list and a new file costs its own faces.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections import OrderedDict

import numpy as np

from mediamind.store.rejected_faces import _iou

# Two faces this alike are one person. Higher than what joins the frames of one file: with
# thousands of faces to compare, 0.45 finds somebody similar for one face in six, 0.50 for one in
# seventy, and still finds the person's own other pictures nine times out of ten.
SAME_PERSON_SIM = 0.50
SAME_PICTURE_SIM = 0.95  # the same picture saved twice shows nobody more often
SEEN_ENOUGH = 3
REMOVED_ENOUGH = 2
GOOD_GUESS = 0.44
_BLOCK = 1024
_INDEXES = 4  # indexes remembered (one, unless each folder still has its own)


class _Looks:
    """Faces and their looks. `like` compares a face once with each of them."""

    def __init__(self) -> None:
        self.place: dict = {}          # key -> row in `rows`
        self.files: list[str] = []
        self.rows = np.zeros((0, 0), dtype=np.float32)
        self._near: dict = {}          # key asked about -> (rows compared so far, those like it)

    def add(self, found: list[tuple]) -> None:
        """found: (key, file, embedding bytes)."""
        size = self.rows.shape[1] * 4 or (len(found[0][2]) if found else 0)
        found = [f for f in found if size and len(f[2]) == size]
        if not found:
            return
        new = np.frombuffer(b"".join(f[2] for f in found), dtype=np.float32).reshape(len(found), -1)
        new = new / np.maximum(np.linalg.norm(new, axis=1, keepdims=True), 1e-12)
        for key, file, _ in found:
            self.place[key] = len(self.files)
            self.files.append(file)
        self.rows = np.concatenate([self.rows, new]) if len(self.rows) else new

    def like(self, keys: list, looks: np.ndarray) -> list[np.ndarray]:
        """For each key, with its look: the rows of everyone here that looks like it."""
        total = len(self.rows)
        behind: dict[int, list[int]] = {}
        for i, key in enumerate(keys):
            upto = self._near.get(key, (0, None))[0]
            if upto < total:
                behind.setdefault(upto, []).append(i)
        none = np.zeros(0, dtype=np.int64)
        for upto, which in behind.items():
            for lo in range(0, len(which), _BLOCK):
                part = which[lo:lo + _BLOCK]
                hits = looks[part] @ self.rows[upto:].T >= SAME_PERSON_SIM
                for i, row in zip(part, hits):
                    known = self._near.get(keys[i], (0, none))[1]
                    self._near[keys[i]] = (total, np.concatenate([known, np.flatnonzero(row) + upto]))
        return [self._near.get(key, (0, none))[1] for key in keys]

    def pictures(self, rows, look: np.ndarray, file: str, enough: int) -> tuple[int, bool]:
        """(different pictures among `rows` besides `file`, counted up to `enough`; whether one of
        them is the very same picture in another file)."""
        seen: set[str] = {file}
        kept: list[np.ndarray] = []
        copy = False
        for r in rows:
            if len(kept) >= enough:
                break
            if self.files[r] in seen:
                continue
            other = self.rows[r]
            if float(other @ look) >= SAME_PICTURE_SIM:
                copy = True
            elif not any(float(other @ k) >= SAME_PICTURE_SIM for k in kept):
                seen.add(self.files[r])
                kept.append(other)
        return len(kept), copy


class _Index:
    def __init__(self) -> None:
        self.unnamed = _Looks()
        self.removed = _Looks()
        self.regions = (0, 0)  # how many removed faces were read, and the last one's id


# ponytail: in memory, 2 KB a face nobody named and about a second to build for 10,000 of them at the
# first question after a start; keep the pairs in the index if there are ever hundreds of thousands.
_lock = threading.Lock()
_indexes: OrderedDict[tuple[str, str], _Index] = OrderedDict()


def _index(conn: sqlite3.Connection, provider_id: str) -> _Index:
    path = next(r[2] for r in conn.execute("PRAGMA database_list") if r[1] == "main")
    key = (path, provider_id)
    found = _indexes.setdefault(key, _Index())
    _indexes.move_to_end(key)
    while len(_indexes) > _INDEXES:
        _indexes.popitem(last=False)
    return found


def _unnamed_now(conn: sqlite3.Connection, provider_id: str) -> dict[int, tuple]:
    """Every face without a name, face id -> key. An id can be given to another face after a
    rescan, so the key has the file and the box too. Answered from an index of the table alone."""
    columns = "SELECT id, file_id, bbox_x1, bbox_y1, bbox_x2, bbox_y2 FROM main.faces WHERE provider_id = ? AND person_id "
    return {r[0]: tuple(r) for r in conn.execute(
        columns + "IS NULL UNION ALL " + columns + "IN (SELECT id FROM main.persons WHERE name IS NULL)",
        (provider_id, provider_id))}


def _read_unnamed(conn: sqlite3.Connection, index: _Index, now: dict[int, tuple]) -> None:
    looks = index.unnamed
    if len(looks.files) > 2000 and len(looks.files) > 2 * len(now):  # most were named or removed since
        looks = index.unnamed = _Looks()
    new = [i for i, key in now.items() if key not in looks.place]
    if new:
        looks.add([(now[r[0]], r[1], r[2]) for r in conn.execute(
            """SELECT f.id, COALESCE(fi.content_hash, 'file:' || fi.id), f.embedding
               FROM main.faces f JOIN main.files fi ON fi.id = f.file_id
               WHERE f.embedding IS NOT NULL AND f.id IN (SELECT value FROM json_each(?))""", (json.dumps(new),))])


def _read_removed(conn: sqlite3.Connection, index: _Index, provider_id: str) -> None:
    """The looks of the faces the user removed: the face is gone, what the scan read of it is still
    in `embeddings`, under the same content, frame and box."""
    count, last = conn.execute(
        "SELECT COUNT(*), COALESCE(MAX(id), 0) FROM main.rejected_face_regions WHERE provider_id = ?",
        (provider_id,)).fetchone()
    if (count, last) == index.regions:
        return
    before, upto = index.regions
    added = conn.execute("SELECT COUNT(*) FROM main.rejected_face_regions WHERE provider_id = ? AND id > ?",
                         (provider_id, upto)).fetchone()[0]
    if before + added != count:  # some were taken back
        index.removed, upto = _Looks(), 0
    best: dict[int, tuple[float, int]] = {}  # removed face -> (overlap, what the scan read of it)
    for r in conn.execute(
            """SELECT r.id, r.frame_no, r.bbox_x1, r.bbox_y1, r.bbox_x2, r.bbox_y2, e.id AS look, e.frame_no AS frame,
                      e.bbox_x1 AS x1, e.bbox_y1 AS y1, e.bbox_x2 AS x2, e.bbox_y2 AS y2
               FROM main.rejected_face_regions r
               JOIN main.embeddings e ON e.content_hash = r.content_hash AND e.provider_id = r.provider_id
               WHERE r.provider_id = ? AND r.id > ? AND e.dim > 0 AND e.bbox_x1 IS NOT NULL""", (provider_id, upto)):
        if r["frame_no"] is not None and r["frame_no"] != r["frame"]:
            continue
        overlap = _iou((r["bbox_x1"], r["bbox_y1"], r["bbox_x2"], r["bbox_y2"]), (r["x1"], r["y1"], r["x2"], r["y2"]))
        if overlap >= 0.5 and overlap > best.get(r["id"], (0.0, 0))[0]:
            best[r["id"]] = (overlap, r["look"])
    face_of = {look: face for face, (_, look) in best.items()}
    index.removed.add([(face_of[r[0]], r[1], r[2]) for r in conn.execute(
        "SELECT id, content_hash, vector FROM main.embeddings WHERE id IN (SELECT value FROM json_each(?))",
        (json.dumps(list(face_of)),))])
    index.regions = (count, last)


def strangers(conn: sqlite3.Connection, face_ids) -> set[int]:
    """Those of these faces that are strangers (see the module docstring). Reads only. A face with
    a name is never one."""
    wanted = json.dumps(sorted(set(face_ids)))
    if wanted == "[]":
        return set()
    guess = {r[0]: r[1] for r in conn.execute(
        """SELECT pm.face_id, MAX(pm.confidence) FROM pending_matches pm JOIN main.persons p ON p.id = pm.person_id
           WHERE pm.decision IS NULL AND p.name IS NOT NULL AND pm.face_id IN (SELECT value FROM json_each(?))
           GROUP BY pm.face_id""", (wanted,))}
    of_provider: dict[str, list[int]] = {}
    for face, provider in conn.execute(
            "SELECT id, provider_id FROM main.faces WHERE id IN (SELECT value FROM json_each(?))", (wanted,)):
        if guess.get(face, 0.0) < GOOD_GUESS:
            of_provider.setdefault(provider, []).append(face)
    out: set[int] = set()
    with _lock:
        for provider, faces in of_provider.items():
            index = _index(conn, provider)
            now = _unnamed_now(conn, provider)
            _read_unnamed(conn, index, now)
            _read_removed(conn, index, provider)
            looks = index.unnamed
            faces = [i for i in faces if i in now and now[i] in looks.place]
            if not faces:
                continue
            at = [looks.place[now[i]] for i in faces]
            alone = [n for n, i in enumerate(faces) if i not in guess]
            if index.removed.rows.shape[1] == looks.rows.shape[1]:
                gone = index.removed.like([now[i] for i in faces], looks.rows[at])
                for n, i in enumerate(faces):
                    enough = REMOVED_ENOUGH if i in guess else 1
                    count, copy = index.removed.pictures(gone[n], looks.rows[at[n]], looks.files[at[n]], enough)
                    if count >= enough or copy:
                        out.add(i)
            alone = [n for n in alone if faces[n] not in out]
            here = np.zeros(len(looks.files), dtype=bool)
            here[[looks.place[k] for k in now.values() if k in looks.place]] = True
            near = looks.like([now[faces[n]] for n in alone], looks.rows[[at[n] for n in alone]])
            for n, rows in zip(alone, near):
                others, _ = looks.pictures(rows[here[rows]], looks.rows[at[n]], looks.files[at[n]], SEEN_ENOUGH - 1)
                if others < SEEN_ENOUGH - 1:
                    out.add(faces[n])
    return out
