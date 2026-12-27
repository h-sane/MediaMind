"""Teach who's who: user-named example faces drive person assignment.

An *example* is any face the user explicitly put on a person — a durable
`face_assignments` row with `source='user'` (taught here, confirmed from
review, or moved by hand), unless they said not to learn from it: that face keeps its name
and stays answered, and only the matching leaves it out (`Example.learn`). Examples are pooled across every registered
library by person name, so Kestrel taught once is recognised everywhere
(the watched Downloads folder included).

`apply_teaching` re-sorts one library's already-detected faces against those
examples with `classify.classify` — no rescan, pure numpy. Confident matches
are attached, borderline ones become pending review (never silent), and faces
that no longer match a taught person are detached from it.
See docs/PEOPLE_TEACHING_DESIGN.md.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Iterable

import numpy as np

from mediamind.core.faces import classify as clf
from mediamind.core.faces import same_file, score_memory
from mediamind.core.faces.score_memory import ScoreMemory
from mediamind.store import face_assignments, face_writes, rejected_matches
from mediamind.store import frame_backfill
from mediamind.store.persons import files_per_person, next_auto_label

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Example:
    face_id: int
    person_id: int
    name: str | None
    embedding: np.ndarray
    learn: bool = True  # False: named by the user, not to be used as an example


def name_key(name: str) -> str:
    return " ".join(name.split()).casefold()


def _faces_with_hash(conn: sqlite3.Connection, provider_id: str, hashes: Iterable[str] | None = None):
    """The faces of this folder's files; with `hashes`, of its files with those contents only."""
    if hashes is not None:
        # From the few files the user named someone in (idx_files_hash) to their faces
        # (idx_faces_file, the whole index's table: the files are this folder's already). Their
        # embeddings are read by `library_examples` for the faces that are examples only.
        return conn.execute(
            """
            SELECT f.id, f.file_id, f.frame_no, f.person_id, NULL AS embedding,
                   f.bbox_x1, f.bbox_y1, f.bbox_x2, f.bbox_y2, fi.content_hash, fi.kind
            FROM files fi CROSS JOIN main.faces f ON f.file_id = fi.id
            WHERE fi.content_hash IN (SELECT value FROM json_each(?))
              AND +f.provider_id = ?
            ORDER BY f.id
            """,
            (json.dumps(sorted(h for h in hashes if h)), provider_id),
        ).fetchall()
    return conn.execute(
        """
        SELECT f.id, f.file_id, f.frame_no, f.person_id, f.embedding,
               f.bbox_x1, f.bbox_y1, f.bbox_x2, f.bbox_y2, fi.content_hash, fi.kind
        FROM faces f JOIN files fi ON fi.id = f.file_id
        WHERE f.provider_id = ?
        """,
        (provider_id,),
    ).fetchall()


def _faces_of_files(conn: sqlite3.Connection, provider_id: str, file_ids: set[int]) -> list:
    ids = sorted(file_ids)
    rows: list = []
    for at in range(0, len(ids), 500):
        part = ids[at:at + 500]
        rows += conn.execute(
            f"""
            SELECT f.id, f.file_id, f.frame_no, f.person_id, f.embedding,
                   f.bbox_x1, f.bbox_y1, f.bbox_x2, f.bbox_y2, fi.content_hash, fi.kind
            FROM faces f JOIN files fi ON fi.id = f.file_id
            WHERE f.file_id IN ({",".join("?" * len(part))}) AND f.provider_id = ?
            ORDER BY f.id
            """,
            (*part, provider_id),
        ).fetchall()
    return rows


def library_examples(conn: sqlite3.Connection, provider_id: str, rows=None) -> list[Example]:
    """Faces in this library that carry a user assignment to their current person: every face the user
    answered. The ones the matching may learn from are those with `learn`."""
    by_hash: dict[str, list[face_assignments.Assignment]] = defaultdict(list)
    for a in conn.execute(
        """SELECT id, content_hash, bbox_x1, bbox_y1, bbox_x2, bbox_y2, person_id, source, frame_no, learn
           FROM face_assignments WHERE provider_id = ? AND source = 'user'""",
        (provider_id,),
    ):
        by_hash[a["content_hash"]].append(face_assignments.Assignment(
            id=a["id"], person_id=a["person_id"], source=a["source"], frame_no=a["frame_no"],
            bbox=(a["bbox_x1"], a["bbox_y1"], a["bbox_x2"], a["bbox_y2"]), learn=bool(a["learn"]),
        ))
    if not by_hash:
        return []
    names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM persons")}
    if rows is not None:
        return _matched(by_hash, names, rows)
    # Matched first, embeddings read after for the faces that are examples: the files the user
    # named someone in hold three times as many faces, and their embeddings were most of the read.
    found = _matched(by_hash, names, _faces_with_hash(conn, provider_id, by_hash))
    blobs = dict(conn.execute("SELECT id, embedding FROM main.faces WHERE id IN (SELECT value FROM json_each(?))",
                              (json.dumps([e.face_id for e in found]),)).fetchall()) if found else {}
    return [Example(e.face_id, e.person_id, e.name, np.frombuffer(blobs[e.face_id], dtype=np.float32), e.learn) for e in found]


def examples_among(conn: sqlite3.Connection, provider_id: str, rows) -> list[Example]:
    """`library_examples` for the faces of a few files (one answer's): it reads only their
    contents' answers, where `library_examples` reads every answer the folder holds."""
    rows = list(rows)
    by_hash = face_assignments.user_assignments_in(conn, provider_id, {r["content_hash"] for r in rows})
    if not by_hash:
        return []
    ids = sorted({a.person_id for cands in by_hash.values() for a in cands})
    names = {r["id"]: r["name"] for r in conn.execute(
        "SELECT id, name FROM main.persons WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(ids),))}
    return _matched(by_hash, names, rows)


def _matched(by_hash, names, rows) -> list[Example]:
    out = []
    for r in rows:
        cands = by_hash.get(r["content_hash"])
        if not cands:
            continue
        m = face_assignments.find_assignment(
            cands, (r["bbox_x1"], r["bbox_y1"], r["bbox_x2"], r["bbox_y2"]), r["frame_no"])
        if m is not None and m.person_id == r["person_id"]:
            out.append(Example(r["id"], m.person_id, names.get(m.person_id),
                               None if r["embedding"] is None else np.frombuffer(r["embedding"], dtype=np.float32),
                               m.learn))
    return out


def named_examples(conn: sqlite3.Connection, provider_id: str) -> dict[str, list[np.ndarray]]:
    """This library's examples for *named* people, keyed by name — what other
    libraries borrow."""
    out: dict[str, list[np.ndarray]] = defaultdict(list)
    for e in library_examples(conn, provider_id):
        if e.name and e.learn:
            out[name_key(e.name)].append(e.embedding)
    return dict(out)


def refused_faces(conn: sqlite3.Connection, provider_id: str, persons: list[int] | None = None) -> dict:
    """{person key: faces the user said are not that person}, keyed as `apply_teaching` keys people.
    Read from the tables themselves: in the app-wide index that is every folder's answers.
    `persons`: only the answers about these."""
    nos: dict[str, list] = defaultdict(list)
    for r in conn.execute(
            """SELECT m.content_hash, m.bbox_x1, m.bbox_y1, m.bbox_x2, m.bbox_y2, m.frame_no, m.person_id, p.name
               FROM main.rejected_matches m JOIN main.persons p ON p.id = m.person_id WHERE m.provider_id = ?"""
            + (" AND m.person_id IN (SELECT value FROM json_each(?))" if persons is not None else ""),
            (provider_id,) if persons is None else (provider_id, json.dumps(persons))):
        nos[r["content_hash"]].append(r)
    if not nos:
        return {}
    found: dict[int, set] = defaultdict(set)
    done: set = set()  # one copy of a file is enough
    for f in conn.execute(
            """SELECT f.id, f.frame_no, f.bbox_x1, f.bbox_y1, f.bbox_x2, f.bbox_y2, fi.content_hash
               FROM main.files fi CROSS JOIN main.faces f ON f.file_id = fi.id
               WHERE fi.content_hash IN (SELECT value FROM json_each(?)) AND +f.provider_id = ?""",
            (json.dumps(sorted(nos)), provider_id)):
        box = (f["bbox_x1"], f["bbox_y1"], f["bbox_x2"], f["bbox_y2"])
        if (f["content_hash"], f["frame_no"], box) in done:
            continue
        done.add((f["content_hash"], f["frame_no"], box))
        for n in nos[f["content_hash"]]:
            if rejected_matches.same_face((n["bbox_x1"], n["bbox_y1"], n["bbox_x2"], n["bbox_y2"]), n["frame_no"],
                                          box, f["frame_no"]):
                found[f["id"]].add(name_key(n["name"]) if n["name"] else ("pid", n["person_id"]))
    out: dict = defaultdict(list)
    for r in conn.execute("SELECT id, embedding FROM main.faces WHERE id IN (SELECT value FROM json_each(?))",
                          (json.dumps(sorted(found)),)):
        for key in found[r["id"]]:
            out[key].append(np.frombuffer(r["embedding"], dtype=np.float32))
    return {k: np.stack(v) for k, v in out.items()}


def pool_foreign_examples(
    open_conns: Iterable[Callable[[], sqlite3.Connection]], provider_id: str,
    on_progress: Callable[[int], None] | None = None,
) -> tuple[dict[str, list[np.ndarray]], dict[str, str]]:
    """Named examples from other libraries. Unreachable libraries are skipped
    (an offline drive must never block sorting). Returns (examples, display names).
    `on_progress(i)` is called before the i-th library (0-based) is read."""
    pooled: dict[str, list[np.ndarray]] = defaultdict(list)
    display: dict[str, str] = {}
    for i, opener in enumerate(open_conns):
        if on_progress is not None:
            on_progress(i)
        try:
            conn = opener()
        except (OSError, sqlite3.Error, Exception):  # LibraryOffline and friends
            continue
        try:
            names = {name_key(r["name"]): r["name"] for r in conn.execute(
                "SELECT name FROM persons WHERE name IS NOT NULL AND provider_id = ?", (provider_id,))}
            for k, embs in named_examples(conn, provider_id).items():
                pooled[k].extend(embs)
                display.setdefault(k, names.get(k, k))
        except sqlite3.Error:
            pass
        finally:
            conn.close()
    return dict(pooled), display


def _ensure_person(conn: sqlite3.Connection, provider_id: str, name: str) -> int:
    known = face_writes.person_named(conn, provider_id, name_key(name))
    if known is not None:
        return known
    return face_writes.add_person(conn, next_auto_label(conn, provider_id), " ".join(name.split()), provider_id)


def _face_row(conn: sqlite3.Connection, face_id: int):
    # The name from the people table itself: in the app-wide index the folder's view of people
    # reads every face of the folder on each query (30 ms and more a face on a big folder).
    return conn.execute(
        """SELECT f.id, f.file_id, f.provider_id, f.person_id, f.frame_no, f.embedding, p.name,
                  f.bbox_x1, f.bbox_y1, f.bbox_x2, f.bbox_y2, fi.content_hash
           FROM faces f JOIN files fi ON fi.id = f.file_id LEFT JOIN main.persons p ON p.id = f.person_id
           WHERE f.id = ?""", (face_id,)).fetchone()


def _say_no(conn: sqlite3.Connection, f, person_id: int) -> None:
    bbox = (f["bbox_x1"], f["bbox_y1"], f["bbox_x2"], f["bbox_y2"])
    loaded = rejected_matches.load_for(conn, f["provider_id"], [f["content_hash"]])
    if not rejected_matches.is_rejected(loaded, f["content_hash"], bbox, person_id, f["frame_no"]):
        rejected_matches.record(conn, f["content_hash"], f["provider_id"], bbox, person_id, f["frame_no"])


def add_examples(conn: sqlite3.Connection, face_ids: list[int], *, person_id: int | None = None,
                 name: str | None = None) -> int:
    """Mark faces as examples of a person (existing id, or a name — found or created). A face
    that carried another name is also recorded as not that person, so no sort puts it back."""
    row = conn.execute("SELECT provider_id FROM faces WHERE id = ?", (face_ids[0],)).fetchone() if face_ids else None
    if row is None:
        raise ValueError("unknown face")
    if person_id is None:
        if not name or not name.strip():
            raise ValueError("a person id or a name is required")
        person_id = _ensure_person(conn, row["provider_id"], name)
    for fid in face_ids:
        f = _face_row(conn, fid)
        if f is None:
            continue
        bbox = (f["bbox_x1"], f["bbox_y1"], f["bbox_x2"], f["bbox_y2"])
        face_writes.set_face_person(conn, fid, person_id)
        if f["content_hash"]:
            # The name it carried, and the one an open question suggested, are both answered No.
            wrong = {q["person_id"] for q in conn.execute(
                "SELECT person_id FROM pending_matches WHERE face_id = ? AND decision IS NULL", (fid,))}
            if f["name"]:
                wrong.add(f["person_id"])
            for pid in wrong - {person_id}:
                _say_no(conn, f, pid)
            rejected_matches.forget(conn, f["content_hash"], f["provider_id"], bbox, person_id, f["frame_no"])
            face_assignments.record_assignment(conn, f["content_hash"], f["provider_id"], bbox, person_id, source="user",
                                               frame_no=f["frame_no"])
        face_writes.drop_open_questions_on_face(conn, fid, person_id)
    link_files(conn, row["provider_id"], {f["file_id"] for f in (_face_row(conn, i) for i in face_ids) if f})
    conn.commit()
    return person_id


def not_person(conn: sqlite3.Connection, face_ids: list[int]) -> list[int]:
    """"That is not them", without saying who it is: the face loses its name and no sort gives it
    that name again. Returns every face changed."""
    changed = []
    for fid in face_ids:
        f = _face_row(conn, fid)
        if f is None or f["person_id"] is None:
            continue
        if f["content_hash"]:
            _say_no(conn, f, f["person_id"])
            bbox = (f["bbox_x1"], f["bbox_y1"], f["bbox_x2"], f["bbox_y2"])
            m = face_assignments.find_assignment(
                face_assignments.assignments_for(conn, f["content_hash"], f["provider_id"]), bbox, f["frame_no"])
            if m is not None:
                face_writes.delete_assignment(conn, m.id)
        face_writes.set_face_person(conn, fid, None)
        changed.append(fid)
    conn.commit()
    return changed


def remove_examples(conn: sqlite3.Connection, face_ids: list[int]) -> None:
    """Un-teach: drop the user assignment and detach the face (the next sort decides again)."""
    for fid in face_ids:
        f = conn.execute(
            """SELECT f.provider_id, f.person_id, f.frame_no, f.bbox_x1, f.bbox_y1, f.bbox_x2, f.bbox_y2, fi.content_hash
               FROM faces f JOIN files fi ON fi.id = f.file_id WHERE f.id = ?""", (fid,)).fetchone()
        if f is None or f["person_id"] is None:
            continue
        existing = face_assignments.assignments_for(conn, f["content_hash"], f["provider_id"])
        m = face_assignments.find_assignment(
            existing, (f["bbox_x1"], f["bbox_y1"], f["bbox_x2"], f["bbox_y2"]), f["frame_no"])
        if m is not None:
            face_writes.delete_assignment(conn, m.id)
        face_writes.set_face_person(conn, fid, None)
    conn.commit()


MEMBER_EXAMPLES = 3


def _video_votes(rows, verdicts: list) -> list:
    """Frames of one video that agree on a person file it under them (clf.VIDEO_VOTE_*): each
    alone is a question, together they are the answer. Someone known from few looks needs closer
    frames, as they do for a picture, and a frame like a refused face never votes."""
    agree: dict = defaultdict(list)
    for i, (r, v) in enumerate(zip(rows, verdicts)):
        if (r["kind"] == "video" and v.decision != clf.UNKNOWN and not v.doubted
                and v.score >= clf.VIDEO_VOTE_SIM + v.bar - clf.AUTO_SIM and v.score - v.runner_up >= clf.MARGIN):
            agree[(r["file_id"], v.person)].append(i)
    out = list(verdicts)
    for frames in agree.values():
        if len(frames) >= clf.VIDEO_VOTE_FRAMES:
            for i in frames:
                out[i] = replace(out[i], decision=clf.AUTO)
    return out


def _one_per_frame(rows, verdicts: list) -> list:
    """Two faces in one picture are two people: when several faces of one frame would be filed
    under the same person, only the closest is; the others become questions."""
    best: dict = {}
    for i, (r, v) in enumerate(zip(rows, verdicts)):
        key = (r["file_id"], r["frame_no"], v.person)
        if v.decision == clf.AUTO and (key not in best or v.score > verdicts[best[key]].score):
            best[key] = i
    out = list(verdicts)
    for i, (r, v) in enumerate(zip(rows, verdicts)):
        if v.decision == clf.AUTO and best[(r["file_id"], r["frame_no"], v.person)] != i:
            out[i] = replace(v, decision=clf.PENDING)
    return out


def _same_file_links(rows, known: dict, answered: set, refused) -> dict:
    """{face id: person key} for faces that join a person already known in their file.
    `known`: {face id: person key}; `answered`: the ids the user named."""
    files: dict = defaultdict(list)
    for r in rows:
        files[r["file_id"]].append(r)
    out: dict = {}
    for faces in files.values():
        people, frames = [known.get(r["id"]) for r in faces], [r["frame_no"] for r in faces]
        # Two faces of one frame are never one person, so a picture has nobody to join.
        if len(set(frames)) < 2 or None not in people:
            continue
        found = same_file.link(
            np.asarray([np.frombuffer(r["embedding"], dtype=np.float32) for r in faces], dtype=np.float32), frames, people,
            [r["id"] in answered for r in faces], lambda i, key: refused(faces[i], key))
        out.update({faces[i]["id"]: key for i, key in found.items()})
    return out


def link_files(conn: sqlite3.Connection, provider_id: str, file_ids: set[int]) -> list[int]:
    """Right after an answer: the unnamed faces of those files that join a person now known in
    them (core/faces/same_file.py). Only faces with no person are touched. Does not commit.
    Returns the faces filed."""
    if not file_ids:
        return []
    marks = ",".join("?" * len(file_ids))
    rows = conn.execute(
        f"""SELECT f.id, f.file_id, f.frame_no, f.person_id, f.embedding, p.name,
                   f.bbox_x1, f.bbox_y1, f.bbox_x2, f.bbox_y2, fi.content_hash
            FROM faces f JOIN files fi ON fi.id = f.file_id LEFT JOIN main.persons p ON p.id = f.person_id
            WHERE f.provider_id = ? AND f.file_id IN ({marks})""", (provider_id, *file_ids)).fetchall()
    # Only these files' answers and Nos: reading the whole folder's took most of a second per
    # answer on a big index.
    answered = {e.face_id for e in examples_among(conn, provider_id, rows)}
    said_no = rejected_matches.load_for(conn, provider_id, {r["content_hash"] for r in rows})
    rejected = {(r["face_id"], r["person_id"]) for r in conn.execute(
        "SELECT face_id, person_id FROM pending_matches WHERE decision = 'rejected'"
        " AND face_id IN (SELECT value FROM json_each(?))", (json.dumps([r["id"] for r in rows]),))}

    def refused(r, pid) -> bool:
        bbox = (r["bbox_x1"], r["bbox_y1"], r["bbox_x2"], r["bbox_y2"])
        return (r["id"], pid) in rejected or rejected_matches.is_rejected(
            said_no, r["content_hash"], bbox, pid, r["frame_no"])

    # Unnamed clusters are not "someone known": only named or answered faces vouch.
    known = {r["id"]: r["person_id"] for r in rows
             if r["person_id"] is not None and (r["name"] or r["id"] in answered)}
    unnamed = {r["id"] for r in rows if r["person_id"] is None or r["id"] not in known}
    found = _same_file_links(rows, known, answered, refused)
    filed = []
    for r in rows:
        pid = found.get(r["id"])
        if pid is None or r["id"] not in unnamed:
            continue
        face_writes.set_face_person(conn, r["id"], pid)
        if r["content_hash"]:
            face_assignments.record_assignment(
                conn, r["content_hash"], provider_id, (r["bbox_x1"], r["bbox_y1"], r["bbox_x2"], r["bbox_y2"]),
                pid, source="cluster", frame_no=r["frame_no"])
        face_writes.drop_open_questions_on_face(conn, r["id"], pid)
        filed.append(r["id"])
    return filed


def _answered_meanwhile(conn: sqlite3.Connection, provider_id: str, rows) -> set[int]:
    """Faces among `rows` (read earlier) that the user has answered since: their person changed or
    they became an example. Read under the write lock. A No changes neither: it is in the Nos,
    which the sort reads again under the lock."""
    if not rows:
        return set()
    ids = json.dumps([r["id"] for r in rows])
    now = {r["id"]: r["person_id"] for r in conn.execute(
        "SELECT id, person_id FROM main.faces WHERE id IN (SELECT value FROM json_each(?))", (ids,))}
    out = {r["id"] for r in rows if r["id"] not in now or now[r["id"]] != r["person_id"]}
    fresh = [{**dict(r), "person_id": now[r["id"]]} for r in rows if r["id"] in now and r["id"] not in out]
    out |= {e.face_id for e in examples_among(conn, provider_id, fresh)}
    return out


def apply_teaching(
    conn: sqlite3.Connection,
    provider_id: str,
    foreign: dict[str, list[np.ndarray]] | None = None,
    foreign_display: dict[str, str] | None = None,
    inbox: bool = False,
    only_file_ids: set[int] | None = None,
    refused: dict | None = None,
    memory: ScoreMemory | None = None,
) -> dict:
    """Re-sort this library's faces against every example (local + foreign). An `inbox` (pictures
    arrive there to be sorted out, core/folder_role.py) has no members, so no guests either.
    With `only_file_ids` only the faces of those files are sorted (an arrival batch): comparing
    every face of a big folder with every example took over a minute for one new picture.
    `refused`: `refused_faces`, for a caller that sorts several folders and has them already.
    `memory`: this folder's `score_memory.of`, for a sort of the whole folder.
    Returns {"people": [{person_id, name, files, examples}], "attached", "pending", "detached"}."""
    # An older engine on the same index (MediaMind stable) saves records without a frame.
    frame_backfill.migrate(conn)
    if only_file_ids is None:
        rows = _faces_with_hash(conn, provider_id)
        local = library_examples(conn, provider_id, rows)
    else:
        # An arrival batch reads its own faces and the named examples only, not every face of the
        # folder (with a real model ~2 KB a face: 200 MB for 100,000 faces, for each batch).
        rows = _faces_of_files(conn, provider_id, only_file_ids)
        local = library_examples(conn, provider_id)
    example_ids = {e.face_id for e in local}

    # key -> embeddings; key is a name for named people (pooled everywhere),
    # ("pid", id) for an unnamed local person that has examples. Someone whose every answered face
    # is left out of the matching keeps a key and no embeddings: nothing is filed under them, and
    # what was filed from those faces is taken back below.
    pool: dict = defaultdict(list)
    key_person: dict = {}
    for e in local:
        key = name_key(e.name) if e.name else ("pid", e.person_id)
        if e.learn:
            pool[key].append(e.embedding)
        key_person.setdefault(key, e.person_id)
    for k, embs in (foreign or {}).items():
        pool[k].extend(embs)
    if not pool and not local:
        return {"people": [], "attached": 0, "pending": 0, "detached": 0}
    examples = {k: np.asarray(v, dtype=np.float32) for k, v in pool.items()}

    # Members: people with a few examples named here. Everyone else is a guest from another
    # folder, asked about only on a clearly better match. A folder with no members of its own
    # (a watched Downloads) sorts everyone alike.
    local_count = defaultdict(int)
    for e in local:
        local_count[name_key(e.name) if e.name else ("pid", e.person_id)] += 1
    members = set() if inbox else {k for k, n in local_count.items() if n >= MEMBER_EXAMPLES}
    guests = frozenset(k for k in examples if k not in members) if members else frozenset()

    scope = [r for r in rows if only_file_ids is None or r["file_id"] in only_file_ids]
    todo = [r for r in scope if r["id"] not in example_ids]
    verdicts = clf.classify(
        np.asarray([np.frombuffer(r["embedding"], dtype=np.float32) for r in todo], dtype=np.float32).reshape(len(todo), -1),
        examples, guests=guests, refused=refused_faces(conn, provider_id) if refused is None else refused,
        memory=memory,
    ) if todo else []
    if memory is not None and todo:
        logger.info("sort: %d faces and %d people, %d pairs compared (%d without the last sort's scores)",
                    len(todo), len(examples), memory.compared, len(todo) * len(examples))
    verdicts = _one_per_frame(todo, _video_votes(todo, verdicts))

    def person_for(key) -> int:
        if key not in key_person:
            key_person[key] = _ensure_person(conn, provider_id, (foreign_display or {}).get(key, key))
        return key_person[key]

    rejected = {(r["face_id"], r["person_id"]) for r in conn.execute(
        "SELECT face_id, person_id FROM pending_matches WHERE decision = 'rejected'")}
    said_no = rejected_matches.load(conn, provider_id)  # the same Nos, surviving rescans
    here: dict[str, int] = {}
    for r in conn.execute("SELECT id, name FROM persons WHERE name IS NOT NULL AND provider_id = ?", (provider_id,)):
        here.setdefault(name_key(r["name"]), r["id"])
    for k in examples:  # resolve local ids for foreign-only names that already exist here
        if k in here:
            key_person.setdefault(k, here[k])

    def is_refused(r, target) -> bool:
        bbox = (r["bbox_x1"], r["bbox_y1"], r["bbox_x2"], r["bbox_y2"])
        return (r["id"], target) in rejected or (
            target is not None and rejected_matches.is_rejected(said_no, r["content_hash"], bbox, target, r["frame_no"]))

    # Faces too unlike a person's examples on their own join them through the same file.
    known = {e.face_id: name_key(e.name) if e.name else ("pid", e.person_id) for e in local}
    # Everything up to here only reads. A person not made yet has no Nos, so the checks below
    # make nobody: the write lock is taken only for the writes that follow, so a click elsewhere
    # (ignoring a face, a move) does not wait out the whole sort and fail with "database is locked".
    def refused_by_key(r, key) -> bool:
        return key in key_person and is_refused(r, key_person[key])

    for r, v in zip(todo, verdicts):
        if v.decision == clf.AUTO and not refused_by_key(r, v.person):
            known[r["id"]] = v.person
    linked = _same_file_links(scope, known, example_ids, refused_by_key)
    verdicts = [clf.Verdict(linked[r["id"]], v.score, v.runner_up, clf.AUTO) if r["id"] in linked else v
                for r, v in zip(todo, verdicts)]

    # The writes start here. Take the write lock first, then look again at the faces the matching
    # was about: the user may have answered some of them while it ran (a Yes, a No, a name), and
    # those answers are newer than what was read above. Writing from the old reading gave a
    # face answered Yes to someone else, or asked about it again (2026-12-14: the same faces
    # came back to "Is this that person?" after each sort, with no message).
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    changed = _answered_meanwhile(conn, provider_id, todo)
    if changed:
        logger.warning("sort: %d faces were answered while the sort ran; their answers are kept", len(changed))
        keep = [i for i, r in enumerate(todo) if r["id"] not in changed]
        todo = [todo[i] for i in keep]
        verdicts = [verdicts[i] for i in keep]
    rejected = {(r["face_id"], r["person_id"]) for r in conn.execute(
        "SELECT face_id, person_id FROM pending_matches WHERE decision = 'rejected'")}
    said_no = rejected_matches.load(conn, provider_id)

    face_writes.drop_open_questions_for_provider(conn, provider_id, only_file_ids)
    taught_ids = set(key_person.values())
    recorded = face_assignments.Recorded(conn, provider_id, {r["content_hash"] for r in todo})

    attached = pending = detached = 0
    for r, v in zip(todo, verdicts):
        bbox = (r["bbox_x1"], r["bbox_y1"], r["bbox_x2"], r["bbox_y2"])
        target = person_for(v.person) if v.decision in (clf.AUTO, clf.PENDING) else None
        refused = is_refused(r, target)
        if v.decision == clf.AUTO and not refused:
            if r["person_id"] != target:
                face_writes.set_face_person(conn, r["id"], target)
                attached += 1
            if r["content_hash"]:
                recorded.record(r["content_hash"], bbox, target, "cluster", r["frame_no"])
            continue
        if r["person_id"] is not None and r["person_id"] in taught_ids | ({target} if target else set()):
            face_writes.set_face_person(conn, r["id"], None)
            if r["content_hash"]:
                face_writes.drop_cluster_assignments(conn, r["content_hash"], provider_id, r["person_id"], r["frame_no"])
                recorded.dropped(r["content_hash"], r["person_id"], r["frame_no"])
            detached += 1
        if v.decision == clf.PENDING and not refused:
            pending += face_writes.add_pending_match(conn, r["id"], target, v.score)

    for key, pid in key_person.items():
        if key not in examples:
            continue
        c = examples[key].mean(axis=0)
        face_writes.set_person_centroid(conn, pid, (c / max(np.linalg.norm(c), 1e-12)).astype(np.float32).tobytes())
    conn.commit()

    ids = json.dumps(sorted(set(key_person.values())) if only_file_ids is None else [])
    files_of = files_per_person(conn, json.loads(ids))
    label = {r["id"]: r["name"] or r["auto_label"] for r in conn.execute(
        "SELECT id, name, auto_label FROM main.persons WHERE id IN (SELECT value FROM json_each(?))", (ids,))}
    people = []
    for key, pid in key_person.items() if only_file_ids is None else ():  # an arrival batch counts nobody
        people.append({"person_id": pid, "name": label.get(pid), "files": files_of.get(pid, 0),
                       "examples": len(examples.get(key, ()))})
    people.sort(key=lambda p: -p["files"])
    return {"people": people, "attached": attached, "pending": pending, "detached": detached}


def apply_in_registry(registry, library_id: str, conn: sqlite3.Connection, provider_id: str,
                      on_progress: Callable[[int, int, str, str], None] | None = None, refresher=None) -> dict:
    """apply_teaching with examples pooled from every other registered library.
    They come from the app's cache (core/example_cache.py) when `refresher` says it is up to
    date; otherwise every library is read, which takes seconds with many folders.
    `on_progress(done, total, phase, detail)`: "checking" per library read, then "sorting"."""
    from mediamind.store.db import open_library_db, reads_unified

    if reads_unified() or (refresher is not None and refresher.current()):
        from mediamind.core import example_cache
        from mediamind.store import global_people as gp_store

        gp = gp_store.open_global_db()
        try:
            foreign, display = example_cache.foreign_examples(
                gp, provider_id, library_id, {lib.id for lib in registry.list()})
        finally:
            gp.close()
    else:
        others = [lib for lib in registry.list() if lib.id != library_id]
        openers = [(lambda p=lib.path: open_library_db(Path(p))) for lib in others]
        step = (lambda i: on_progress(i, len(others), "checking", others[i].name)) if on_progress else None
        foreign, display = pool_foreign_examples(openers, provider_id, step)
    if on_progress is not None:
        on_progress(0, 0, "sorting", "")
    from mediamind.core.folder_role import is_inbox

    result = apply_teaching(conn, provider_id, foreign, display, inbox=is_inbox(registry, library_id),
                            memory=score_memory.of(library_id, provider_id))
    if reads_unified():
        _drop_ghost_names()
    return result


def _drop_ghost_names() -> None:
    from mediamind.store import ghost_names
    from mediamind.store.unified_overview import app_wide

    try:
        conn = app_wide()
        try:
            ghost_names.remove(conn)
        finally:
            conn.close()
    except Exception:  # tidying up: the sort itself has succeeded
        logger.exception("removing names with no faces failed")
