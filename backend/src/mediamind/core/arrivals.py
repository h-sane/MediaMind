"""What happens to a batch of new files in a watched folder, after ingest has indexed them
(docs/WATCHDOG_PLAN.md D2, §8). Runs as one `arrivals` job; its result is the strip's summary.

1. Recorded as arrivals (Suggestions asks only about these).
2. Copy check against every fingerprinted file anywhere (D3). A copy is never filed and never
   deleted by itself; Suggestions offers Remove this copy / Keep both.
3. Sorted against the named examples of every folder, read from the global cache (D5).
4. Faces nobody could name go to the unknown pool (D4).
5. Sure matches of a person who has a folder are filed there when the folder opted in (D6),
   copy-then-delete through placement.execute_moves (journaled, undoable from Suggestions).
6. Named people with no folder yet are listed, so Suggestions can ask for one.
7. A file that arrived inside one person's folder but shows only other people is recorded, so
   Suggestions can say where it belongs (core/misplaced.py).
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from pathlib import Path
from typing import Callable, NamedTuple

import numpy as np

from mediamind.core import copies as copies_elsewhere
from mediamind.core import dedupe, departed, example_cache, folder_role, foreground, home_prompts, keeper, misplaced, placement, unknown_faces, video_copies, video_signature
from mediamind.core.faces import teach
from mediamind.core.scanner import KIND_IMAGE, KIND_VIDEO
from mediamind.store import duplicates as duplicates_store
from mediamind.store import face_writes, fingerprints, inbox_writes
from mediamind.store import global_people as gp_store
from mediamind.store.db import open_library_db
from mediamind.store.pending_repeats import open_folded
from mediamind.store.file_lookup import file_rows_for

logger = logging.getLogger(__name__)

AUTO_FILE_LABEL = "auto-file"
MAX_EXACT_IN_RESULT = 5


def _record_arrivals(conn: sqlite3.Connection, rels: list[str]) -> None:
    face_writes.record_arrivals(conn, rels, time.time())
    conn.commit()


def other_folder(registry, path: str, library_id: str | None) -> str:
    """Where the other copy lives, as the user knows it: "BANDS\\KESTREL"."""
    lib = registry.get(library_id) if library_id else None
    parent = Path(path).parent
    if lib is not None:
        try:
            rel = parent.relative_to(lib.root)
            return str(Path(lib.name) / rel) if rel.parts else lib.name
        except ValueError:
            pass
    return str(parent)


def record_copies(gp: sqlite3.Connection, registry, library_id: str, copies: list[fingerprints.Copy]) -> list[dict]:
    """Keep each pair as an open row, and return them; `added` says which are new."""
    out = []
    now = time.time()
    presence = copies_elsewhere.Presence(registry.list())
    # Drives are asked before the first write: every other writer waits for this one to end.
    waiting = {(r["path"], os.path.normcase(r["other_path"])) for r in gp.execute(
        "SELECT path, other_path FROM arrival_copies WHERE resolved IS NULL")}
    # A vault takes over a second a file: past the time allowed the listing that found them counts,
    # and copies.close_dead asks again later.
    until = time.monotonic() + copies_elsewhere.CLOSE_SECONDS
    gone = {p for p in {c.other_path for c in copies if (c.arrival.path, os.path.normcase(c.other_path)) not in waiting}
            if time.monotonic() < until and presence.missing(p)}
    for p in gone:
        departed.note(p)  # the index and an older listing still had it
    for c in copies:
        if c.other_path in gone:
            continue
        a = c.arrival
        row = None
        for r in gp.execute("SELECT id, content_hash, other_path FROM arrival_copies WHERE path = ? AND resolved IS NULL", (a.path,)).fetchall():
            if r["content_hash"] != a.content_hash or presence.state(r["other_path"]) == copies_elsewhere.GONE:
                inbox_writes.resolve_arrival_copy(gp, r["id"], "stale")  # an older version of this file, or a copy gone since
            elif os.path.normcase(r["other_path"]) == os.path.normcase(c.other_path):
                row = r
        folder = other_folder(registry, c.other_path, c.other_library_id)
        if row is None:
            cid = inbox_writes.add_arrival_copy(
                gp, c.kind, library_id, a.path, a.content_hash, a.size, c.other_path, c.other_library_id, folder, now)
        else:
            cid = row["id"]
        out.append({"id": cid, "kind": c.kind, "path": a.path, "other_path": c.other_path, "other_folder": folder,
                    "added": row is None})
    gp.commit()
    return out


def _member(conn: sqlite3.Connection, root: Path, rel: str) -> dict | None:
    """A file as the Duplicates page lists it, from the index (its size in pixels read once)."""
    got = file_rows_for(conn, [rel], "id, path, size, mtime, kind, content_hash, width, height")
    if not got:
        return None
    m = dict(got[0])
    m["path"] = rel
    if m["kind"] == KIND_IMAGE and not m["width"]:
        m["width"], m["height"] = dedupe._image_dimensions(root / rel)
    return m


def _keeper(m: dict) -> tuple:
    """Which copy is marked to keep in the check's record; the page itself decides by core/keeper.py."""
    folder = Path(m["path"]).parent.name
    return ((m["width"] or 0) * (m["height"] or 0), m["size"] or 0, not keeper.is_generic_folder(folder), -(m["mtime"] or 0.0))


def _show_duplicates(conn: sqlite3.Connection, root: Path, rows, copies: list[fingerprints.Copy],
                     pairs: dict[str, str], videos: dict[str, video_signature.VideoSignature] = {}) -> int:
    """New files that copy one already in this folder, or each other, go on the folder's
    Duplicates page at once (the latest check's groups), so neither it nor Suggestions waits for
    a new check. A copy in another folder stays an arrival copy only: that page lists one folder."""
    found: list[tuple[dict, dict, str]] = []
    by_path = {str(root / r["path"]): r["path"] for r in rows}
    for c in copies:
        try:
            other = Path(c.other_path).relative_to(root).as_posix()
        except ValueError:
            continue
        rel = by_path.get(c.arrival.path)
        new, old = (_member(conn, root, rel) if rel else None), _member(conn, root, other)
        if new and old:
            found.append((new, old, copies_elsewhere.MATCH[c.kind]))
    # Copies that arrived together: the first one stands for the rest; a lookalike of an earlier
    # picture of the batch joins that picture.
    first: dict[str, str] = {}
    pictures: list[tuple[str, int]] = []
    copied = {c.arrival.path for c in copies}
    for r in rows:
        if not r["content_hash"] or not r["size"] or str(root / r["path"]) in copied:
            continue
        if r["content_hash"] in first:
            new, old = _member(conn, root, r["path"]), _member(conn, root, first[r["content_hash"]])
            if new and old:
                found.append((new, old, "exact"))
            continue
        first[r["content_hash"]] = r["path"]
        ph = r["phash"]
        if not (ph and fingerprints._hash16(ph) and fingerprints.tells_apart(ph)):
            continue
        target = int(ph, 16)
        if pictures:
            dist = fingerprints.hamming(np.array([b for _, b in pictures], np.uint64), target)
            i = int(np.argmin(dist))
            if dist[i] <= fingerprints.LOOKALIKE_DISTANCE:
                new, old = _member(conn, root, r["path"]), _member(conn, root, pictures[i][0])
                if new and old:
                    found.append((new, old, "near"))
                continue
        pictures.append((r["path"], target))
    # Videos of the batch, compared with each other by fingerprint.
    rels = list(videos)
    hashes = {r["path"]: r["content_hash"] for r in rows}
    for i, j in video_signature.matching_pairs([videos[r] for r in rels]):
        if hashes.get(rels[i]) == hashes.get(rels[j]):
            continue
        new, old = _member(conn, root, rels[j]), _member(conn, root, rels[i])
        if new and old:
            found.append((new, old, "exact" if video_signature.same_stream(videos[rels[i]], videos[rels[j]]) else "near"))
    pairs.update({str(root / new["path"]): str(root / old["path"]) for new, old, _ in found})
    return duplicates_store.add_found(conn, found, _keeper)


class Checked(NamedTuple):
    """The copy check of one batch, done and recorded."""
    copies: list[fingerprints.Copy]
    recorded: list[dict]
    pairs: dict[str, str]
    duplicates: int


def check_copies(registry, library_id: str, paths: list[str]) -> Checked:
    """Records the batch as arrivals, and its copies as arrival copies and duplicate sets. Needs
    only what ingest stored, not faces, so it can run before the face model is loaded."""
    lib = registry.get(library_id)
    if lib is None:
        return Checked([], [], {}, 0)
    fingerprints.flush()  # this batch's own hashes, written by ingest
    root = lib.root
    rels = _rels(root, paths)
    gp = gp_store.open_global_db()
    try:
        conn = open_library_db(root)
        try:
            _record_arrivals(conn, rels)
            rows = file_rows_for(conn, rels, "id, path, kind, size, mtime, content_hash, phash")
            arrivals = [fingerprints.Arrival(str(root / r["path"]), r["content_hash"], r["size"] or 0, r["phash"], library_id)
                        for r in rows if r["content_hash"]]
            exists = copies_elsewhere.StillThere(registry)
            copies = fingerprints.find_copies(gp, arrivals, exists)
            gp.commit()  # before the other connection writes: they share one file
            new_videos = [r for r in rows if r["kind"] == KIND_VIDEO and r["content_hash"] and r["size"]]
            videos = dedupe.video_signatures(conn, root, [(r["path"], r["size"], r["mtime"]) for r in new_videos]) if new_videos else {}
            if videos:
                new_hashes = {os.path.normcase(str(root / r["path"])): r["content_hash"] for r in new_videos}
                seen = {frozenset((os.path.normcase(c.arrival.path), os.path.normcase(c.other_path))) for c in copies}
                copies += video_copies.find(registry, library_id, lambda key: key in new_hashes, new_hashes, exists, seen,
                                            size_of=exists.size)
            recorded = record_copies(gp, registry, library_id, copies)
            pairs: dict[str, str] = {}
            duplicates = _show_duplicates(conn, root, rows, copies, pairs, videos)
            return Checked(copies, recorded, pairs, duplicates)
        finally:
            conn.close()
    finally:
        gp.close()


def _rels(root: Path, paths: list[str]) -> list[str]:
    rels = []
    for p in paths:
        try:
            rels.append(Path(p).relative_to(root).as_posix())
        except ValueError:
            continue
    return rels


def run_batch(registry, library_id: str, paths: list[str], provider_id: str | None,
              on_progress: Callable[[int, int, str], None] | None = None,
              never_file: set[str] = frozenset(), faces: bool | Callable[[str], bool] = True,
              checked: Checked | None = None) -> dict:
    """The D2 steps for one batch. Returns the `arrivals` job result (§8). `never_file`
    (normcased paths): found by a catch-up after a restart, so possibly old files an interrupted
    first scan never reached; checked and asked about like the rest, never moved by themselves.
    `faces`: for the whole batch, or per absolute path (a watched folder nested in another has its
    own switch). Files without it (a copies-only watched folder) get the copy check alone.
    `checked`: this batch's `check_copies`, when it was already run; it is never run twice."""
    lib = registry.get(library_id)
    result = {"folder": lib.name if lib else "", "new": 0, "filed": 0, "filed_to": [], "questions": 0,
              "copies": 0, "duplicates": 0, "copies_elsewhere": 0, "exact_copies": [], "ready": 0, "ready_for": [], "no_faces": 0, "unknown_groups": 0, "group_pictures": 0, "needs_home": [],
              "misplaced": 0}
    if lib is None:
        return result
    step = on_progress or (lambda d, t, phase: None)
    root = lib.root
    rels = _rels(root, paths)
    if checked is None:
        step(1, 4 if faces else 1, "checking for copies")
        checked = check_copies(registry, library_id, paths)
    moves: list[placement.Placement] = []
    gp = gp_store.open_global_db()
    try:
        conn = open_library_db(root)
        try:
            rows = file_rows_for(conn, rels, "id, path, kind, size, mtime, content_hash, phash")
            result["new"] = len(rows)
            found_faces = dict(conn.execute(
                f"SELECT file_id, COUNT(*) FROM faces WHERE file_id IN ({','.join('?' * len(rows))}) GROUP BY file_id",
                [r["id"] for r in rows]).fetchall()) if rows else {}
            # For the one summary notification (core/arrival_summary.py); the job runner takes it out of the result.
            result["_summary"] = {"files": {str(root / r["path"]): found_faces.get(r["id"], 0) for r in rows}, "copies": {}}
            if callable(faces):
                face_ids = {r["id"] for r in rows if faces(str(root / r["path"]))}
                looks = bool(face_ids)
            else:
                face_ids = {r["id"] for r in rows} if faces else set()
                looks = faces

            copies, recorded, pairs = checked.copies, checked.recorded, checked.pairs
            result["copies"] = len({c["path"] for c in recorded})
            result["exact_copies"] = [{k: c[k] for k in ("id", "path", "other_path", "other_folder")}
                                      for c in recorded if c["kind"] == "exact"][:MAX_EXACT_IN_RESULT]
            copy_paths = {c["path"] for c in recorded}
            result["duplicates"] = checked.duplicates
            result["copies_elsewhere"] = sum(1 for other in {c["path"]: c["other_path"] for c in reversed(recorded)}.values()
                                             if not placement.within(other, str(root)))  # by each file's closest copy
            summary_copies = result["_summary"]["copies"]
            summary_copies.update({p: [o, library_id] for p, o in pairs.items()})
            for c in reversed(copies):  # the first found of each file is its closest copy
                summary_copies[c.arrival.path] = [c.other_path, c.other_library_id]
            ids = [r["id"] for r in rows if r["id"] in face_ids and str(root / r["path"]) not in copy_paths]
            if not looks:
                return result

            step(2, 4, "matching faces")
            if provider_id and any(found_faces.get(i) for i in ids):  # else 6 s of reading examples for nothing
                # One piece of background reading: beside a page being answered it would multiply
                # both their times (8 files took 80 s this way, 3 s alone; 2026-12-23).
                with foreground.behind_pages():
                    example_cache.refresh_library(gp, library_id, conn)
                    foreign, display = example_cache.foreign_examples(
                        gp, provider_id, library_id, {l.id for l in registry.list()})
                    teach.apply_teaching(conn, provider_id, foreign, display,
                                         inbox=folder_role.is_inbox(registry, library_id), only_file_ids=set(ids))
            marks = ",".join("?" * len(ids))
            if ids:
                of_these = ("FROM pending_matches pm JOIN faces f ON f.id = pm.face_id"
                            f" WHERE pm.decision IS NULL AND f.file_id IN ({marks})")
                people = {r[0] for r in conn.execute("SELECT DISTINCT pm.person_id " + of_these, ids)}
                if people:  # the ones that are really asked (store/pending_repeats.py)
                    result["questions"] = conn.execute(
                        "SELECT COUNT(*) " + of_these + " AND pm.id IN (SELECT value FROM json_each(?))",
                        (*ids, json.dumps(list(open_folded(conn, people))))).fetchone()[0]

            step(3, 4, "looking for new faces")
            unknown_faces.prune(gp, library_id, conn)
            if ids:
                unknown_faces.add(gp, library_id, conn.execute(
                    f"""SELECT f.id, f.provider_id, f.embedding, fi.content_hash FROM faces f
                        JOIN files fi ON fi.id = f.file_id LEFT JOIN persons p ON p.id = f.person_id
                        WHERE f.file_id IN ({marks}) AND p.name IS NULL
                          AND NOT EXISTS (SELECT 1 FROM pending_matches pm WHERE pm.face_id = f.id AND pm.decision IS NULL)""",
                    ids).fetchall())
            result["unknown_groups"] = unknown_faces.regroup(gp)
            if ids:
                result["no_faces"] = conn.execute(
                    f"SELECT COUNT(*) FROM files fi WHERE fi.id IN ({marks}) AND NOT EXISTS"
                    " (SELECT 1 FROM faces f WHERE f.file_id = fi.id)", ids).fetchone()[0]

            named = placement._named_files(conn, library_id, root, ids)
            primaries = placement.primary_folders(gp)
            moves, questions = placement.classify(named, primaries, placement.group_rules(gp),
                                                  settled=placement.settled_groups(gp))
            result["group_pictures"] = len(questions)
            # A destination folder: a new picture in Kestrel's folder that only shows Willow.
            result["misplaced"] = misplaced.record(gp, library_id, named, primaries)
            homeless = home_prompts.without_home(named, primaries, home_prompts.dismissed(gp))
            result["needs_home"] = sorted((n for n, _ in homeless.values()), key=str.casefold)
        finally:
            conn.close()

        moves = [m for m in moves if os.path.normcase(str(m.file.abs_path)) not in never_file]
        waiting = moves
        if moves and placement.auto_file_enabled(gp, library_id):
            step(4, 4, "filing")
            declined = {r["content_hash"] for r in gp.execute("SELECT content_hash FROM filing_declined")}
            moves = placement.already_there([m for m in moves if m.file.content_hash not in declined])[0]
            if moves:
                res = placement.execute_moves(gp, registry, moves, label=AUTO_FILE_LABEL)
                result["filed"] = res["moved"]
                if res["moved"]:
                    result["filed_to"] = sorted({n for m in moves for n in m.file.names.values()}, key=str.casefold)
        # Ready to move from here (Who's who's "Ready to move"): those nothing filed.
        result["ready"] = max(0, len(waiting) - result["filed"])
        if result["ready"]:
            result["ready_for"] = sorted({n for m in waiting for n in m.file.names.values()}, key=str.casefold)
    finally:
        gp.close()
    return result
