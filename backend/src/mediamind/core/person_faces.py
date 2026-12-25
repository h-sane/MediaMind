"""What MediaMind knows a person by (docs/PEOPLE_TAB_V4_DESIGN.md).

Only faces the user confirmed are examples; the ones filed by themselves are never learned from.
`evidence` shows all of it for one person: the examples, how much each one decides, the faces filed
from them with how close they are, and what is still being asked. `answer` changes it, and
`recheck` sorts that person's faces again, so taking away a wrong example also takes back what was
filed because of it.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

import numpy as np

from mediamind.core import example_cache, folder_role
from mediamind.core.who import Who, outermost
from mediamind.core.faces import classify as clf
from mediamind.core.faces.in_file import video_position
from mediamind.core.faces import corrections, teach
from mediamind.core.people_hub import Person, Snapshot
from mediamind.store import face_answers, face_assignments, face_writes
from mediamind.store.db import open_library_db
from mediamind.store.pending_repeats import open_folded
from mediamind.store.unified_overview import app_wide, folders_holding

logger = logging.getLogger(__name__)

# An example this unlike all the others is worth a second look.
ODD_ONE = 0.25

_FACE = """SELECT f.id, f.file_id, f.frame_no, f.person_id, f.provider_id, f.embedding,
                  f.bbox_x1, f.bbox_y1, f.bbox_x2, f.bbox_y2, fi.content_hash, fi.kind, fi.path
           FROM faces f JOIN files fi ON fi.id = f.file_id """


def _same(r) -> tuple:
    """One face of one picture, however many copies of the file there are."""
    return r["content_hash"] or r["file_id"], r["frame_no"], round(r["bbox_x1"]), round(r["bbox_y1"])


def _seen_as(r) -> tuple:
    """What the user judges as one thing: a face in a picture, and a person in a whole video."""
    return _same(r) if r["kind"] == "image" else (r["content_hash"] or r["file_id"],)


def _once(rows) -> list:
    seen: dict[tuple, object] = {}
    for r in rows:
        seen.setdefault(_same(r), r)
    return list(seen.values())


def _embedding(r) -> np.ndarray:
    return np.frombuffer(r["embedding"], dtype=np.float32)


def _persons(p: Person) -> list[int]:
    return sorted({m.local_person_id for m in p.entry.members})


def _faces_of(conn: sqlite3.Connection, persons: list[int]) -> tuple[str, list, dict[int, teach.Example]]:
    """(the face model most of them are from, their faces of that model, the answered ones by id)."""
    rows = conn.execute(_FACE + "WHERE f.person_id IN (SELECT value FROM json_each(?)) ORDER BY f.id",
                        (json.dumps(persons),)).fetchall()
    if not rows:
        return "", [], {}
    provider = Counter(r["provider_id"] for r in rows).most_common(1)[0][0]
    rows = [r for r in rows if r["provider_id"] == provider]
    return provider, rows, {e.face_id: e for e in teach.examples_among(conn, provider, rows)}


def _units(rows) -> np.ndarray:
    return clf._unit(np.stack([_embedding(r) for r in rows]))


def evidence(snap: Snapshot, p: Person) -> dict:
    """The faces page of one person. `examples` has each face once; `filed` and `questions` have a
    video once, however many frames they were found in (`ids` has them all). Scores are what the
    matching itself would give."""
    persons, key = _persons(p), teach.name_key(p.entry.name or "")
    with closing(app_wide()) as conn:
        provider, rows, answered = _faces_of(conn, persons)
        # The questions Who's who would ask, by the same rule (store/pending_repeats.py): one a file,
        # none about a face that has a name or a file that already has them.
        first_of = {i: first for first, rest in open_folded(conn, set(persons)).items() for i in (first, *rest)}
        question = {face: first_of[i] for i, face in conn.execute(
            "SELECT id, face_id FROM pending_matches WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(list(first_of)),))}
        asked = conn.execute(_FACE + "WHERE f.id IN (SELECT value FROM json_each(?))",
                             (json.dumps(list(question)),)).fetchall()
        refused = teach.refused_faces(conn, provider, persons).get(key) if provider else None
        # Where each file lies: a face that is only asked about can then be shown, played and deleted.
        paths = {r["id"]: str(Path(r["root"]) / r["path"]) for r in conn.execute(
            "SELECT f.id, v.root, f.path FROM files f JOIN volumes v ON v.id = f.volume_id"
            " WHERE f.id IN (SELECT value FROM json_each(?))", (json.dumps([r["file_id"] for r in (*rows, *asked)]),))}
    mine = _once(r for r in rows if r["id"] in answered)
    # A copy of an answered picture is answered with it.
    known = {_same(r) for r in mine}
    filed = [r for r in _once(rows) if _same(r) not in known]
    asked = [r for r in _once(asked) if _same(r) not in known]
    learned = [r for r in mine if answered[r["id"]].learn]
    L = _units(learned) if learned else None
    bar = clf.bar_for(L) if learned else None

    def out(r, **more) -> dict:
        return {"face_id": r["id"], "library_id": snap.library_of(r["file_id"]), "file_id": r["file_id"],
                "name": r["path"].rpartition("/")[2], "kind": r["kind"], "frame_no": r["frame_no"],
                "width": round(r["bbox_x2"] - r["bbox_x1"]), "path": paths.get(r["file_id"]),
                "at": video_position(r["frame_no"]) if r["kind"] == "video" else None, **more}

    def scored(faces: list) -> list[tuple]:
        """(face, score, id of the closest example, closer to a refused face)."""
        if not faces or L is None:
            return [(r, None, None, False) for r in faces]
        E = _units(faces)
        score = clf.person_scores(E, {key: L})[1][:, 0]
        near = (E @ L.T).argmax(axis=1)
        no = clf._doubted(E, L, refused) if refused is not None else np.zeros(len(faces), dtype=bool)
        return [(r, float(s), learned[n]["id"], bool(d)) for r, s, n, d in zip(faces, score, near, no)]

    def folded(found: list[tuple], together=_seen_as) -> list[dict]:
        groups: dict = defaultdict(list)
        for f in found:
            groups[together(f[0])].append(f)
        shown = []
        for g in groups.values():
            _, score, near, no = max(g, key=lambda f: (not f[3], f[1] if f[1] is not None else -1.0))
            widest = max(g, key=lambda f: f[0]["bbox_x2"] - f[0]["bbox_x1"])[0]
            shown.append(out(widest, ids=[f[0]["id"] for f in g], score=None if score is None else round(score, 3),
                             near=near, like_refused=no, sure=score is not None and score >= bar and not no))
        return shown

    by_itself, questions = folded(scored(filed)), folded(scored(asked), lambda r: question[r["id"]])
    decides = Counter(e["near"] for e in by_itself)
    alike = {}
    if L is not None and len(learned) > 1:
        S = L @ L.T
        np.fill_diagonal(S, -1)
        alike = {r["id"]: float(np.sort(row)[-clf.TOP_K:].mean()) if len(row) > clf.TOP_K else float(row.max())
                 for r, row in zip(learned, S)}
    # In a file where a sure face of theirs is, a less close one was joined to it (same_file.py).
    sure_files = {r["file_id"] for r in mine} | {e["file_id"] for e in by_itself if e["sure"]}
    for e in by_itself:
        e["same_file"] = not e["sure"] and e["file_id"] in sure_files
    examples = [out(r, learn=answered[r["id"]].learn, decides=decides.get(r["id"], 0),
                    alike=round(alike[r["id"]], 3) if r["id"] in alike else None,
                    odd=r["id"] in alike and alike[r["id"]] < ODD_ONE) for r in mine]
    examples.sort(key=lambda e: (not e["learn"], not e["odd"], -e["decides"], -e["width"]))
    by_itself.sort(key=lambda e: (e["sure"], not e["like_refused"], e["score"] if e["score"] is not None else -1.0))
    questions.sort(key=lambda e: -(e["score"] or 0))
    return {
        "ready": True, "name": p.entry.name, "examples": examples, "filed": by_itself, "questions": questions,
        "refused": 0 if refused is None else len(refused), "looks": clf.looks(L) if learned else 0,
        "bar": bar, "unsure": sum(1 for e in by_itself if not e["sure"] and not e["same_file"]),
    }


def overview(snap: Snapshot) -> dict[str, dict]:
    """For everyone named: how many examples and different looks, how many pictures and videos were
    filed by themselves, and in how many somebody is asked about them. The People page's "worth a
    look" is made of these. A copy counts with its original, as in `evidence`."""
    named = {i: q for i, q in snap.people.items() if q.entry.name}
    who = {m.local_person_id: i for i, q in named.items() for m in q.entry.members}
    with closing(app_wide()) as conn:
        plain = conn.cursor()
        plain.row_factory = None
        content = dict(plain.execute("SELECT id, COALESCE(content_hash, id) FROM files").fetchall())
        providers = [r[0] for r in plain.execute(
            "SELECT DISTINCT provider_id FROM face_assignments WHERE source = 'user'").fetchall()]
        answered = [e for provider in providers for e in teach.library_examples(conn, provider)]
        lies_in = {r[0]: r[1:] for r in plain.execute(
            """SELECT id, file_id, frame_no, ROUND(bbox_x1), ROUND(bbox_y1) FROM faces
               WHERE id IN (SELECT value FROM json_each(?))""", (json.dumps([e.face_id for e in answered]),))}
        asked = plain.execute(
            """SELECT pm.person_id, f.file_id FROM pending_matches pm JOIN faces f ON f.id = pm.face_id
               WHERE pm.id IN (SELECT value FROM json_each(?))""", (json.dumps(list(open_folded(conn))),)).fetchall()
    own: dict[str, dict[tuple, bool]] = defaultdict(dict)  # person -> answered face -> learned from
    files: dict[str, set] = defaultdict(set)  # person -> what holds an answered face of them
    looks: dict[str, list] = defaultdict(list)
    for e in answered:
        if (i := who.get(e.person_id)) is None:
            continue
        file_id, *face = lies_in[e.face_id]
        own[i][content[file_id], *face] = e.learn
        files[i].add(content[file_id])
        if e.learn:
            looks[i].append(e.embedding)
    questions: dict[str, set] = defaultdict(set)
    for person_id, file_id in asked:
        if (i := who.get(person_id)) is not None:
            questions[i].add(content[file_id])
    return {i: {"examples": sum(own[i].values()), "left_out": len(own[i]) - sum(own[i].values()),
                "filed": len({content[f] for f in q.seen if f in content} - files[i]), "questions": len(questions[i]),
                "looks": clf.looks(clf.distinct(np.stack(looks[i]))) if looks[i] else 0}
            for i, q in named.items()}


# --- answers ------------------------------------------------------------------------------------

YES, NO, LEARN, LEAVE_OUT, SOMEONE = "yes", "no", "learn", "leave_out", "someone"


def in_files(p: Who, file_ids: list[int]) -> list[int]:
    """Their faces in these files."""
    with closing(app_wide()) as conn:
        return [r[0] for r in conn.execute(
            """SELECT id FROM faces WHERE file_id IN (SELECT value FROM json_each(?))
               AND person_id IN (SELECT value FROM json_each(?))""", (json.dumps(file_ids), json.dumps(p.persons)))]


_undo: dict[str, dict] = {}  # the last answers, while the engine runs
_UNDO_KEPT = 50


def _undoable(faces: list[dict], more: bool) -> str:
    token = uuid.uuid4().hex
    _undo[token] = {"faces": faces, "more": more}
    for old in list(_undo)[:-_UNDO_KEPT]:
        _undo.pop(old, None)
    return token


def take_back(p: Who, token: str) -> dict | None:
    """Undo of one `answer`: its faces are what they were, and the sort that follows gets back what
    went with them. None when that answer can't be undone any more."""
    if (saved := _undo.pop(token, None)) is None:
        return None
    persons = sorted(p.persons)
    with closing(app_wide()) as conn:
        before = _faces_of(conn, persons)[2]
        try:
            face_answers.put_back(conn, saved["faces"])
        except sqlite3.IntegrityError:
            logger.warning("an answer can't be undone: somebody it names is gone", exc_info=True)
            return None
        conn.commit()
        after = _faces_of(conn, persons)[2]
    return {"changed": len(saved["faces"]), "more": saved["more"], "bare": bool(before) and not after,
            "files": sorted({file_id for s in saved["faces"] for _, file_id, _ in s["copies"]})}


def answer(registry, p: Who, face_ids: list[int], say: str, name: str | None = None) -> dict:
    """What the user says about faces on this person's page. Returns {"changed", "files", "bare", "undo"}:
    the files whose faces changed, whether this took away the last face the person was known by, and
    what `take_back` undoes it with."""
    persons = set(p.persons)
    with closing(app_wide()) as conn:
        rows = conn.execute(_FACE + "WHERE f.id IN (SELECT value FROM json_each(?))", (json.dumps(face_ids),)).fetchall()
        _, faces, before = _faces_of(conn, sorted(persons))
        # A face refused, or no longer learned from, also takes away others that were like it.
        undo = _undoable(face_answers.remember(conn, rows), more=say in (NO, SOMEONE, LEAVE_OUT))
        if say in (LEARN, LEAVE_OUT):
            # Every copy of the picture shares the one answer, kept by content.
            ids = set()
            for r in rows:
                found = face_assignments.find_assignment(
                    [a for a in face_assignments.assignments_for(conn, r["content_hash"], r["provider_id"])
                     if a.source == "user" and a.person_id in persons],
                    (r["bbox_x1"], r["bbox_y1"], r["bbox_x2"], r["bbox_y2"]), r["frame_no"])
                if found is not None:
                    ids.add(found.id)
            face_assignments.set_learn(conn, sorted(ids), say == LEARN)
            conn.commit()
            return {"changed": len(ids), "files": [], "bare": False, "undo": undo}
        library_of = outermost(conn, registry, {r["file_id"] for r in rows})
    by_library: dict[str, list] = defaultdict(list)
    for r in rows:
        if r["file_id"] in library_of:
            by_library[library_of[r["file_id"]]].append(r)
    changed = 0
    for library_id, found in by_library.items():
        with closing(open_library_db(registry.get(library_id).root)) as conn:
            theirs = [r["id"] for r in found if r["person_id"] in persons]
            asked = [r for r in found if r["person_id"] not in persons]
            if say in (YES, SOMEONE):
                given = p.name if say == YES else name
                changed += len(found)
                if given:
                    corrections.name_faces(registry, library_id, conn, [r["id"] for r in found], name=given)
                else:  # nobody named yet: the same person, by number
                    corrections.name_faces(registry, library_id, conn, [r["id"] for r in found], person_id=min(persons))
            else:
                changed += len(corrections.not_them(registry, library_id, conn, theirs))
                for r in asked:  # an open question about them: the face keeps whoever it has
                    for person_id in persons:
                        teach._say_no(conn, r, person_id)
                        face_writes.drop_open_questions_on_face(conn, r["id"], person_id)
                    changed += 1
                conn.commit()
    with closing(app_wide()) as conn:
        after = _faces_of(conn, sorted(persons))[2]
    return {"changed": changed, "files": sorted({r["file_id"] for r in rows}), "bare": bool(before) and not after, "undo": undo}


# --- looking again --------------------------------------------------------------------------------

def _take_back(conn: sqlite3.Connection, persons: list[int]) -> int:
    """The last face they were known by turned out to be somebody else: what was filed from it goes too."""
    provider, rows, answered = _faces_of(conn, persons)
    back = [r for r in rows if r["id"] not in answered]
    for r in back:
        face_writes.set_face_person(conn, r["id"], None)
        if r["content_hash"]:
            face_writes.drop_cluster_assignments(conn, r["content_hash"], provider, r["person_id"], r["frame_no"])
    face_writes.drop_open_questions_about(conn, persons)
    conn.commit()
    return len(back)


def _maybe_them(conn: sqlite3.Connection, provider: str, key: str) -> list[int]:
    """Files with a face nobody named that comes close enough to this person to be asked about."""
    pool = [e for _, _, name, e in example_cache._app_examples(provider) if teach.name_key(name) == key]
    if not pool:
        return []
    plain = conn.cursor()
    plain.row_factory = None
    rows = plain.execute("""SELECT f.file_id, f.embedding FROM faces f LEFT JOIN persons p ON p.id = f.person_id
                            WHERE f.provider_id = ? AND p.name IS NULL""", (provider,)).fetchall()
    if not rows:
        return []
    F = np.frombuffer(b"".join(r[1] for r in rows), dtype=np.float32).reshape(len(rows), -1)
    score = clf.person_scores(F, {key: np.stack(pool)})[1][:, 0]
    return sorted({rows[i][0] for i in np.flatnonzero(score >= clf.SUGGEST_SIM)})


def recheck(registry, p: Who, *, more: bool = False, bare: bool = False, files=(), ctx=None) -> dict:
    """Sort this person's faces again, everywhere: the ones filed by themselves, the open
    questions about them, and `files`. `more` also looks through every face nobody named yet.
    Returns how many of their faces there were and are."""
    persons, key = p.persons, p.key
    with closing(app_wide()) as conn:
        before = _faces_of(conn, persons)
        if bare:
            _take_back(conn, persons)
        provider, rows, answered = _faces_of(conn, persons)
        provider = provider or before[0] or p.provider_id
        asked = [r["file_id"] for r in conn.execute(
            """SELECT DISTINCT f.file_id FROM pending_matches pm JOIN faces f ON f.id = pm.face_id
               WHERE pm.decision IS NULL AND pm.person_id IN (SELECT value FROM json_each(?))""", (json.dumps(persons),))]
        wanted = {*files, *asked, *(r["file_id"] for r in rows if r["id"] not in answered)}
        if more and provider:
            wanted.update(_maybe_them(conn, provider, key))
        holding = folders_holding(conn)
        refused = teach.refused_faces(conn, provider) if provider else {}
        known = {lib.id: lib for lib in registry.list()}
        scanned = {r["folder_id"] for r in conn.execute("SELECT DISTINCT folder_id FROM scans WHERE type = 'faces'")}
        by_folder: dict[str, set[int]] = defaultdict(set)
        for r in conn.execute("SELECT id, volume_id, path_key FROM files WHERE id IN (SELECT value FROM json_each(?))",
                              (json.dumps(sorted(wanted)),)):
            here = [i for i in holding(r["volume_id"], r["path_key"]) if i in known]
            for folder in [i for i in here if i in scanned] or here[:1]:
                by_folder[folder].add(r["id"])
    from mediamind.store import global_people as gp_store

    for n, (library_id, ids) in enumerate(by_folder.items()):
        if ctx is not None:
            if ctx.cancelled():
                break
            ctx.report_progress(n, len(by_folder), "matching", folder=known[library_id].path)
        with closing(gp_store.open_global_db()) as gp:
            foreign, display = example_cache.foreign_examples(gp, provider, library_id, set(known))
        with closing(open_library_db(Path(known[library_id].path))) as conn:
            teach.apply_teaching(conn, provider, foreign, display, only_file_ids=ids, refused=refused,
                                 inbox=folder_role.is_inbox(registry, library_id))
    with closing(app_wide()) as conn:
        now = {r["id"] for r in _faces_of(conn, persons)[1]}
        questions = len(open_folded(conn, set(persons)))
    had = {r["id"] for r in before[1]}
    logger.info("recheck of one person: %d files in %d folders, %d faces taken back, %d added, %d questions open",
                len(wanted), len(by_folder), len(had - now), len(now - had), questions)
    return {"person": p.name, "taken_back": len(had - now), "added": len(now - had), "questions": questions, "files": len(wanted)}
