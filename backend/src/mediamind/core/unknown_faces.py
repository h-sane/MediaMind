"""Unknown faces from watched-folder arrivals (docs/WATCHDOG_PLAN.md D4).

A face nobody could name waits in a pool in global_people.sqlite3. Similar faces (the same
person-similarity the scan's clustering uses) join up across batches and folders; a group is
asked about ("who is this?") only once its faces are in MIN_FILES different files. A file is
its content hash, so a video's frames count once and so do exact copies (look-alike copies are
never pooled: the copy check keeps them out). One-off faces stay and are checked again with
every batch.
"""

from __future__ import annotations

import sqlite3
import time
from collections import defaultdict

import numpy as np

from mediamind.core.faces.clustering import DEFAULT_EPS
from mediamind.core.faces import teach
from mediamind.store import pool_writes

SAME_PERSON_SIM = 1.0 - DEFAULT_EPS  # DBSCAN's cosine distance, as a similarity
SAME_FACE_SIM = 0.99  # one face re-detected by a rescan; different faces are far below this
MIN_FILES = 3
_CHUNK = 512


def add(gp: sqlite3.Connection, library_id: str, faces: list[sqlite3.Row]) -> None:
    """faces: rows with id, provider_id, content_hash, embedding."""
    now = time.time()
    pool_writes.add_unknown_faces(
        gp,
        [(library_id, f["id"], f["provider_id"], f["content_hash"], f["embedding"], now) for f in faces
         if f["content_hash"] and f["embedding"] is not None])
    gp.commit()


def _still_unknown(conn: sqlite3.Connection, pooled: list[sqlite3.Row]) -> set[int]:
    """The pooled face ids that are still the same unnamed faces. A people scan deletes and
    re-inserts every face, so an id alone may now be someone else's: the face must still be in
    the same file (content hash) with the same embedding."""
    keep: set[int] = set()
    for lo in range(0, len(pooled), _CHUNK):
        part = {r["face_id"]: r for r in pooled[lo:lo + _CHUNK]}
        for r in conn.execute(
                """SELECT f.id, f.provider_id, f.embedding, fi.content_hash FROM faces f
                   JOIN files fi ON fi.id = f.file_id LEFT JOIN persons p ON p.id = f.person_id
                   WHERE p.name IS NULL AND f.id IN (%s)""" % ",".join("?" * len(part)), list(part)):
            old = part[r["id"]]
            if (r["content_hash"] == old["file_key"] and r["provider_id"] == old["provider_id"]
                    and len(r["embedding"]) == len(old["embedding"])):
                a, b = _unit([r["embedding"], old["embedding"]])
                if float(a @ b) >= SAME_FACE_SIM:
                    keep.add(r["id"])
    return keep


def prune(gp: sqlite3.Connection, library_id: str, conn: sqlite3.Connection) -> None:
    """Drop this library's pooled faces that are gone, were named some other way, or whose id
    a rescan gave to another face."""
    pooled = gp.execute("SELECT face_id, provider_id, file_key, embedding FROM unknown_faces WHERE library_id = ?",
                        (library_id,)).fetchall()
    if not pooled:
        return
    keep = _still_unknown(conn, pooled)
    pool_writes.delete_unknown_faces(gp, library_id, [r["face_id"] for r in pooled if r["face_id"] not in keep])
    gp.commit()


def forget_library(gp: sqlite3.Connection, library_id: str) -> None:
    """The folder no longer looks for faces in arrivals: its pooled faces go. A group left with
    fewer than MIN_FILES files is no longer asked about (open_groups)."""
    pool_writes.delete_library_unknown_faces(gp, library_id)
    gp.commit()


def _unit(blobs: list[bytes]) -> np.ndarray:
    e = np.asarray([np.frombuffer(b, dtype=np.float32) for b in blobs], dtype=np.float32)
    return e / np.maximum(np.linalg.norm(e, axis=1, keepdims=True), 1e-12)


def _components(e: np.ndarray, start: list[int]) -> list[int]:
    """Union-find over faces at least SAME_PERSON_SIM alike; `start` pre-links faces (their group)."""
    parent = list(start)

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for lo in range(0, len(e), _CHUNK):
        sims = e[lo:lo + _CHUNK] @ e.T
        for a, b in zip(*np.nonzero(sims >= SAME_PERSON_SIM)):
            ra, rb = root(lo + int(a)), root(int(b))
            if ra != rb:
                parent[max(ra, rb)] = min(ra, rb)
    return [root(i) for i in range(len(e))]


def regroup(gp: sqlite3.Connection) -> int:
    """Join new faces to waiting groups and make the groups that now span MIN_FILES files.
    Returns how many groups were created."""
    # ponytail: recomputes all pairs of open faces each batch (chunked, ~20k faces is fine);
    # keep components between batches if the pool grows past that.
    rows = gp.execute(
        """SELECT u.rowid AS rid, u.provider_id, u.file_key, u.embedding, u.group_id FROM unknown_faces u
           LEFT JOIN unknown_groups g ON g.id = u.group_id
           WHERE u.group_id IS NULL OR g.state IS NULL ORDER BY u.rowid""").fetchall()
    created = 0
    by_provider: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for r in rows:
        by_provider[r["provider_id"]].append(r)
    for faces in by_provider.values():
        first_of_group: dict[int, int] = {}
        start = []
        for i, r in enumerate(faces):
            start.append(first_of_group.setdefault(r["group_id"], i) if r["group_id"] else i)
        comps: dict[int, list[int]] = defaultdict(list)
        for i, c in enumerate(_components(_unit([r["embedding"] for r in faces]), start)):
            comps[c].append(i)
        for members in comps.values():
            groups = sorted({faces[i]["group_id"] for i in members if faces[i]["group_id"]})
            loose = [faces[i]["rid"] for i in members if not faces[i]["group_id"]]
            if not loose:
                continue
            if groups:
                gid = groups[0]
            elif len({faces[i]["file_key"] for i in members}) >= MIN_FILES:
                gid = pool_writes.new_unknown_group(gp, time.time())
                created += 1
            else:
                continue
            pool_writes.put_unknown_faces_in_group(gp, gid, loose)
    gp.commit()
    return created


def open_groups(gp: sqlite3.Connection, max_faces: int = 12) -> list[dict]:
    """Groups waiting for an answer, newest first: their file count and up to `max_faces` faces,
    one per file before a second from the same file."""
    out = []
    for g in gp.execute("SELECT id, created_at FROM unknown_groups WHERE state IS NULL ORDER BY created_at DESC, id DESC"):
        faces = gp.execute("SELECT library_id, face_id, file_key FROM unknown_faces WHERE group_id = ? ORDER BY rowid",
                           (g["id"],)).fetchall()
        files = {f["file_key"] for f in faces}
        if len(files) < MIN_FILES:
            continue  # some were named elsewhere or are gone
        seen: set[str] = set()
        firsts = [f for f in faces if f["file_key"] not in seen and not seen.add(f["file_key"])]
        picked = (firsts + [f for f in faces if f not in firsts])[:max_faces]
        out.append({"id": g["id"], "file_count": len(files), "at": g["created_at"],
                    "faces": [{"library_id": f["library_id"], "face_id": f["face_id"]} for f in picked]})
    return out


# Two open groups whose average faces are at least this alike are asked about as maybe one person.
# Below SAME_PERSON_SIM on purpose: groups that close already joined by themselves.
MAYBE_SAME_SIM = SAME_PERSON_SIM - 0.12
MAX_MAYBE_SAME = 20


def _open_ids(gp: sqlite3.Connection, ids: list[int]) -> set[int]:
    return {r["id"] for r in gp.execute(
        "SELECT id FROM unknown_groups WHERE state IS NULL AND id IN (%s)" % ",".join("?" * len(ids)), ids)}


def merge_groups(gp: sqlite3.Connection, keep_id: int, other_ids: list[int]) -> bool:
    """"Same person": the faces of `other_ids` join `keep_id`, so the person is asked about as one
    row. False (nothing changes) when any of them is not an open group or there is nothing to join."""
    others = sorted({i for i in other_ids if i != keep_id})
    if not others or _open_ids(gp, [keep_id, *others]) != {keep_id, *others}:
        return False
    for other in others:
        pool_writes.merge_unknown_groups(gp, keep_id, other)
    gp.commit()
    return True


def keep_apart(gp: sqlite3.Connection, a: int, b: int) -> bool:
    """"Not the same person": the two groups are not suggested together again."""
    if a == b or _open_ids(gp, [a, b]) != {a, b}:
        return False
    pool_writes.keep_unknown_groups_apart(gp, a, b)
    gp.commit()
    return True


def maybe_same(gp: sqlite3.Connection, group_ids: list[int] | None = None) -> list[dict]:
    """Pairs of open groups that may be one person, most alike first: {a, b, similarity}, `a` the
    older group. Pairs kept apart are left out; `group_ids` limits it to the groups shown."""
    rows = gp.execute(
        """SELECT u.group_id, u.provider_id, u.embedding FROM unknown_faces u
           JOIN unknown_groups g ON g.id = u.group_id WHERE g.state IS NULL""").fetchall()
    wanted = set(group_ids) if group_ids is not None else None
    by_group: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for r in rows:
        if wanted is None or r["group_id"] in wanted:
            by_group[r["group_id"]].append(r)
    apart = {(r["a"], r["b"]) for r in gp.execute("SELECT a, b FROM unknown_groups_apart")}
    by_provider: dict[str, list[tuple[int, np.ndarray]]] = defaultdict(list)
    for gid, faces in by_group.items():
        provider = faces[0]["provider_id"]
        same = [f["embedding"] for f in faces if f["provider_id"] == provider
                and len(f["embedding"]) == len(faces[0]["embedding"])]
        mean = _unit(same).mean(axis=0)
        by_provider[provider].append((gid, mean / max(float(np.linalg.norm(mean)), 1e-12)))
    out = []
    for groups in by_provider.values():
        groups.sort()
        for i, (ga, ea) in enumerate(groups):
            for gb, eb in groups[i + 1:]:
                sim = float(ea @ eb)
                if sim >= MAYBE_SAME_SIM and (ga, gb) not in apart:
                    out.append({"a": ga, "b": gb, "similarity": round(sim, 4)})
    out.sort(key=lambda p: -p["similarity"])
    return out[:MAX_MAYBE_SAME]


def _faces_by_library(gp: sqlite3.Connection, group_id: int) -> dict[str, list[sqlite3.Row]] | None:
    g = gp.execute("SELECT state FROM unknown_groups WHERE id = ?", (group_id,)).fetchone()
    if g is None or g["state"] is not None:
        return None
    out: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for r in gp.execute("SELECT library_id, face_id, provider_id, file_key, embedding FROM unknown_faces"
                        " WHERE group_id = ?", (group_id,)):
        out[r["library_id"]].append(r)
    return dict(out)


def _close(gp: sqlite3.Connection, group_id: int, state: str) -> None:
    pool_writes.close_unknown_group(gp, group_id, state)
    gp.commit()


def name_group(gp: sqlite3.Connection, registry, group_id: int, name: str) -> list[str] | None:
    """Make the group's faces examples of `name` in their libraries ("Someone new") and refresh
    the example cache. Returns the libraries touched (to sort again), None for an unknown or
    already answered group."""
    from mediamind.core import example_cache
    from mediamind.store.db import open_library_db

    by_lib = _faces_by_library(gp, group_id)
    if by_lib is None:
        return None
    touched = []
    for library_id, pooled in by_lib.items():
        lib = registry.get(library_id)
        if lib is None:
            continue
        conn = open_library_db(lib.root)
        try:
            ids = sorted(_still_unknown(conn, pooled))
            if ids:
                person_id = teach.add_examples(conn, ids, name=name)
                _say_no_for_dropped(gp, conn, group_id, library_id, person_id)
                example_cache.refresh_library(gp, library_id, conn)
                touched.append(library_id)
        finally:
            conn.close()
    _close(gp, group_id, "named")
    return touched


def _dropped_from(group_id: int) -> str:
    return f"dropped-from:{group_id}"


def drop_face(gp: sqlite3.Connection, group_id: int, library_id: str, face_id: int) -> bool:
    """"Not this one": the face leaves an open group for a closed group of its own, so naming the
    rest never names it and regroup never brings it back; naming the group then says No to that
    name for it. False when it isn't in that open group."""
    row = gp.execute(
        """SELECT u.rowid AS rid FROM unknown_faces u JOIN unknown_groups g ON g.id = u.group_id
           WHERE u.group_id = ? AND u.library_id = ? AND u.face_id = ? AND g.state IS NULL""",
        (group_id, library_id, face_id)).fetchone()
    if row is None:
        return False
    own = pool_writes.new_unknown_group(gp, time.time(), _dropped_from(group_id))
    pool_writes.put_unknown_faces_in_group(gp, own, [row["rid"]])
    gp.commit()
    return True


def _say_no_for_dropped(gp: sqlite3.Connection, conn: sqlite3.Connection, group_id: int, library_id: str,
                        person_id: int) -> None:
    """The faces taken out of this group ("Not this one") are not `person_id`, so sorting with
    the group's new examples never names them that."""
    from mediamind.store import rejected_matches

    dropped = gp.execute(
        """SELECT u.face_id, u.provider_id, u.file_key, u.embedding FROM unknown_faces u
           JOIN unknown_groups g ON g.id = u.group_id WHERE g.state = ? AND u.library_id = ?""",
        (_dropped_from(group_id), library_id)).fetchall()
    for face_id in _still_unknown(conn, dropped):
        f = conn.execute(
            """SELECT f.provider_id, f.bbox_x1, f.bbox_y1, f.bbox_x2, f.bbox_y2, fi.content_hash
               FROM faces f JOIN files fi ON fi.id = f.file_id WHERE f.id = ?""", (face_id,)).fetchone()
        if f is not None and f["content_hash"]:
            bbox = (f["bbox_x1"], f["bbox_y1"], f["bbox_x2"], f["bbox_y2"])
            rejected_matches.record(conn, f["content_hash"], f["provider_id"], bbox, person_id)
    conn.commit()


def dismiss_group(gp: sqlite3.Connection, registry, group_id: int) -> bool:
    """"Not someone I know": the faces are ignored (store.rejected_faces), so no rescan brings
    them back."""
    from mediamind.store.db import open_library_db
    from mediamind.store.rejected_faces import reject_face

    by_lib = _faces_by_library(gp, group_id)
    if by_lib is None:
        return False
    for library_id, pooled in by_lib.items():
        lib = registry.get(library_id)
        if lib is None:
            continue
        conn = open_library_db(lib.root)
        try:
            for fid in sorted(_still_unknown(conn, pooled)):
                reject_face(conn, fid)
        finally:
            conn.close()
    _close(gp, group_id, "dismissed")
    return True
