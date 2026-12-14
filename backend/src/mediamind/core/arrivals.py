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

import logging
import os
import sqlite3
import time
from pathlib import Path
from typing import Callable

from mediamind.core import example_cache, folder_role, home_prompts, misplaced, placement, unknown_faces
from mediamind.core.faces import teach
from mediamind.core.reachability import is_root_reachable
from mediamind.store import face_writes, fingerprints, inbox_writes
from mediamind.store import global_people as gp_store
from mediamind.store.db import open_library_db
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


def _exists_check(registry) -> Callable[[str, str | None], bool | None]:
    def exists(path: str, library_id: str | None) -> bool | None:
        lib = registry.get(library_id) if library_id else None
        if lib is not None and not is_root_reachable(lib.root):
            return None  # offline: trust the index
        return os.path.isfile(path)
    return exists


def _record_copies(gp: sqlite3.Connection, registry, library_id: str, copies: list[fingerprints.Copy]) -> list[dict]:
    out = []
    now = time.time()
    for c in copies:
        a = c.arrival
        row = gp.execute("SELECT id FROM arrival_copies WHERE path = ? AND resolved IS NULL", (a.path,)).fetchone()
        folder = other_folder(registry, c.other_path, c.other_library_id)
        if row is None:
            cid = inbox_writes.add_arrival_copy(
                gp, c.kind, library_id, a.path, a.content_hash, a.size, c.other_path, c.other_library_id, folder, now)
        else:
            cid = row["id"]
        out.append({"id": cid, "kind": c.kind, "path": a.path, "other_path": c.other_path, "other_folder": folder})
    gp.commit()
    return out


def run_batch(registry, library_id: str, paths: list[str], provider_id: str | None,
              on_progress: Callable[[int, int, str], None] | None = None,
              never_file: set[str] = frozenset(), faces: bool | Callable[[str], bool] = True) -> dict:
    """The D2 steps for one batch. Returns the `arrivals` job result (§8). `never_file`
    (normcased paths): found by a catch-up after a restart, so possibly old files an interrupted
    first scan never reached; checked and asked about like the rest, never moved by themselves.
    `faces`: for the whole batch, or per absolute path (a watched folder nested in another has its
    own switch). Files without it (a copies-only watched folder) get the copy check alone."""
    lib = registry.get(library_id)
    result = {"folder": lib.name if lib else "", "new": 0, "filed": 0, "filed_to": [], "questions": 0,
              "copies": 0, "exact_copies": [], "unknown_groups": 0, "group_pictures": 0, "needs_home": [],
              "misplaced": 0}
    if lib is None:
        return result
    step = on_progress or (lambda d, t, phase: None)
    fingerprints.flush()  # this batch's own hashes, written by ingest
    root = lib.root
    rels = []
    for p in paths:
        try:
            rels.append(Path(p).relative_to(root).as_posix())
        except ValueError:
            continue
    moves: list[placement.Placement] = []
    gp = gp_store.open_global_db()
    try:
        conn = open_library_db(root)
        try:
            _record_arrivals(conn, rels)
            rows = file_rows_for(conn, rels, "id, path, kind, size, content_hash, phash")
            result["new"] = len(rows)
            if callable(faces):
                face_ids = {r["id"] for r in rows if faces(str(root / r["path"]))}
                looks = bool(face_ids)
            else:
                face_ids = {r["id"] for r in rows} if faces else set()
                looks = faces

            step(1, 4 if looks else 1, "checking for copies")
            arrivals = [fingerprints.Arrival(str(root / r["path"]), r["content_hash"], r["size"] or 0, r["phash"])
                        for r in rows if r["content_hash"]]
            copies = fingerprints.find_copies(gp, arrivals, _exists_check(registry))
            recorded = _record_copies(gp, registry, library_id, copies)
            result["copies"] = len(recorded)
            result["exact_copies"] = [{k: c[k] for k in ("id", "path", "other_path", "other_folder")}
                                      for c in recorded if c["kind"] == "exact"][:MAX_EXACT_IN_RESULT]
            copy_paths = {c["path"] for c in recorded}
            ids = [r["id"] for r in rows if r["id"] in face_ids and str(root / r["path"]) not in copy_paths]
            if not looks:
                return result

            step(2, 4, "matching faces")
            if provider_id:
                example_cache.refresh_library(gp, library_id, conn)
                foreign, display = example_cache.foreign_examples(
                    gp, provider_id, library_id, {l.id for l in registry.list()})
                teach.apply_teaching(conn, provider_id, foreign, display, inbox=folder_role.is_inbox(registry, library_id),
                                     only_file_ids=set(ids))
            marks = ",".join("?" * len(ids))
            if ids:
                result["questions"] = conn.execute(
                    f"""SELECT COUNT(*) FROM (SELECT DISTINCT f.file_id, pm.person_id FROM pending_matches pm
                        JOIN faces f ON f.id = pm.face_id WHERE pm.decision IS NULL AND f.file_id IN ({marks}))""",
                    ids).fetchone()[0]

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
        if moves and placement.auto_file_enabled(gp, library_id):
            step(4, 4, "filing")
            declined = {r["content_hash"] for r in gp.execute("SELECT content_hash FROM filing_declined")}
            moves = placement.already_there([m for m in moves if m.file.content_hash not in declined])[0]
            if moves:
                res = placement.execute_moves(gp, registry, moves, label=AUTO_FILE_LABEL)
                result["filed"] = res["moved"]
                if res["moved"]:
                    result["filed_to"] = sorted({n for m in moves for n in m.file.names.values()}, key=str.casefold)
    finally:
        gp.close()
    return result
