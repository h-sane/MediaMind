"""What the migration would not decide for the user, and how an answer is applied to the one index.

Every function takes a plain connection to `index.sqlite3` (`open_index`), not a folder's view:
a person and a face are the same ones in every folder that holds them.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from itertools import combinations
from pathlib import Path

from mediamind.core.faces.in_file import video_position
from mediamind.core.reachability import is_root_reachable
from mediamind.store import face_writes
from mediamind.store.migrate_index import _BOX, _same_face
from mediamind.store.persons import dismiss_merge_suggestion, merge_persons
from mediamind.store.unified_views import open_index

logger = logging.getLogger("mediamind.settle")

# What each kind can be answered with, besides a person's number. Every kind can be dismissed.
ANSWERS = {"split_name": ("same", "different"), "two_names": ("none",), "face_named_two_ways": ("none",),
           "name_against_no": ("none",)}


SHOWN_PER_PERSON = 4  # enough to tell two people apart without a long wait for pictures


def _folder_of(conn: sqlite3.Connection, volume_id: int, path_key: str) -> sqlite3.Row | None:
    for folder in conn.execute("SELECT id, path FROM folders WHERE volume_id = ?", (volume_id,)):
        if not folder["path"] or path_key.startswith(folder["path"].casefold() + "/"):
            return folder
    return None


def _gone(root: str, folder: str, path: str) -> bool:
    """Deleted, not merely out of reach: its folder answers and the file is not in it."""
    home = Path(root) / folder
    if not is_root_reachable(home):  # cached, so a locked vault is not asked about every file
        return False
    try:
        os.stat(Path(root) / path)
    except FileNotFoundError:
        return home.is_dir()  # asked again: it may have gone since the cached answer
    except OSError:
        return False
    return False


def _shown(conn: sqlite3.Connection, face_id: int) -> dict | None:
    """The face as the app shows it: a folder that holds its file (for the picture), where the
    file is, and for a video where in it the face was seen (0 to 1)."""
    face = conn.execute(
        "SELECT faces.frame_no, files.volume_id, files.path, files.path_key, files.kind, volumes.root FROM faces "
        "JOIN files ON files.id = faces.file_id JOIN volumes ON volumes.id = files.volume_id "
        "WHERE faces.id = ?", (face_id,)).fetchone()
    folder = _folder_of(conn, face["volume_id"], face["path_key"])
    if folder is None or _gone(face["root"], folder["path"], face["path"]):
        return None
    video = face["kind"] == "video"
    return {"library_id": folder["id"], "face_id": face_id, "path": str(Path(face["root"]) / face["path"]),
            "video": video, "at": video_position(face["frame_no"]) if video else None}


def _faces_of(conn: sqlite3.Connection, person_id: int) -> list[dict]:
    """Their best faces, each from a different file."""
    out, files = [], set()
    for r in conn.execute("SELECT id, file_id FROM faces WHERE person_id = ? ORDER BY confidence DESC, id",
                          (person_id,)):
        if r["file_id"] in files:
            continue
        shown = _shown(conn, r["id"])
        if shown:
            files.add(r["file_id"])
            out.append(shown)
        if len(out) == SHOWN_PER_PERSON:
            break
    return out


def _gone_files(conn: sqlite3.Connection, where: str, value) -> tuple[list[int], int]:
    """Of the files matching `where`: the deleted ones, and how many there are in all."""
    rows = conn.execute("SELECT files.id, files.volume_id, files.path, files.path_key, volumes.root FROM files "
                        f"JOIN volumes ON volumes.id = files.volume_id WHERE {where}", (value,)).fetchall()
    gone = []
    for r in rows:
        folder = _folder_of(conn, r["volume_id"], r["path_key"])
        if folder and _gone(r["root"], folder["path"], r["path"]):
            gone.append(r["id"])
    return gone, len(rows)


def _face_answered(conn: sqlite3.Connection, kind: str, data: dict) -> bool:
    """Its file is deleted, or the user has since said who the face is, or that it is none of them."""
    face = data["face"]
    gone, total = _gone_files(conn, "files.content_hash = ?", face["content_hash"])
    if total and len(gone) == total:
        return True

    def mine(table: str) -> list[sqlite3.Row]:
        return [r for r in conn.execute(f"SELECT * FROM {table} WHERE content_hash = ? AND provider_id = ?",
                                        (face["content_hash"], face["provider_id"])) if _same_face(r, face)]

    # Two folders that never agreed may already hold one of the two names as the user's own answer,
    # given before the move: only a name from outside the question settles that one.
    asked = set(data["persons"]) if kind == "face_named_two_ways" else set()
    if any(r["source"] == "user" and r["person_id"] not in asked for r in mine("face_assignments")):
        return True
    return set(data["persons"]) <= {r["person_id"] for r in mine("rejected_matches")}


def _close_split(conn: sqlite3.Connection, data: dict) -> bool:
    """True when there are no longer two groups under one name to compare. A group that was
    emptied (its faces renamed or ignored, its files deleted) joins the one that is left."""
    names = {}
    for i in data["persons"]:
        for r in conn.execute("SELECT name FROM persons WHERE id = ?", (i,)):
            names[i] = " ".join((r["name"] or "").split()).casefold()
    shown = [i for i in names if _faces_of(conn, i)]
    if len(shown) > 1:
        return len({names[i] for i in shown}) > 1  # renamed apart: already told apart
    keep = shown[0] if shown else next(iter(names), None)
    for other in names:
        if other == keep or names[other] != names[keep]:
            continue
        # Forgotten first, so deleted pictures do not count towards the one who stays.
        face_writes.delete_files(conn, _gone_files(
            conn, "files.id IN (SELECT file_id FROM faces WHERE person_id = ?)", other)[0])
        if not _faces_held(conn, other):
            _merge(conn, other, keep)
    # A group that could not be joined (its faces are in no folder listed here) is still a question.
    return sum(1 for i in names if names[i] == names.get(keep)
               and conn.execute("SELECT 1 FROM persons WHERE id = ?", (i,)).fetchone()) < 2


def _close_answered(conn: sqlite3.Connection) -> None:
    """A question can be answered without its buttons: drop what has nothing left to ask."""
    for item_id in [r["id"] for r in conn.execute("SELECT id FROM migration_conflicts")]:
        row = conn.execute("SELECT kind, data FROM migration_conflicts WHERE id = ?", (item_id,)).fetchone()
        if row is None:
            continue
        data = json.loads(row["data"])
        if row["kind"] == "split_name":
            done = _close_split(conn, data)
        else:
            done = bool(data.get("face")) and _face_answered(conn, row["kind"], data)
        if done:
            conn.execute("DELETE FROM migration_conflicts WHERE id = ?", (item_id,))
            logger.info("settle: item %d (%s) needs no answer any more", item_id, row["kind"])
    conn.commit()


def items(conn: sqlite3.Connection) -> list[dict]:
    _close_answered(conn)
    out = []
    for row in conn.execute("SELECT * FROM migration_conflicts ORDER BY id").fetchall():
        data = json.loads(row["data"])
        people = [dict(r) | {"faces": _faces_of(conn, i)} for i in data.get("persons", [])
                  for r in conn.execute("SELECT id, COALESCE(name, auto_label) AS name FROM persons WHERE id = ?", (i,))]
        face, files, picture = data.get("face"), [], None
        if face:
            files = [r["path"] for r in conn.execute("SELECT path FROM files WHERE content_hash = ?",
                                                     (face["content_hash"],))]
            for f in conn.execute("SELECT faces.* FROM faces JOIN files ON files.id = faces.file_id "
                                  "WHERE content_hash = ? AND provider_id = ?",
                                  (face["content_hash"], face["provider_id"])).fetchall():
                if _same_face(f, face) and (picture := _shown(conn, f["id"])):
                    break
        out.append({"id": row["id"], "kind": row["kind"], "detail": row["detail"], "persons": people,
                    "face": face, "files": files, "picture": picture,
                    "answers": list(ANSWERS.get(row["kind"], ()))})
    return out


def answer(conn: sqlite3.Connection, item_id: int, choice: str) -> None:
    """`choice` is "dismiss", one of the kind's words, the number of the person the face is, or
    "keep:<number>": the names asked about are one person, who keeps that record's name."""
    listed = conn.execute("SELECT 1 FROM migration_conflicts WHERE id = ?", (item_id,)).fetchone()
    item = next((i for i in items(conn) if i["id"] == item_id), None)
    if item is None and listed:
        return  # settled another way since it was shown: nothing left to record
    if item is None:
        raise ValueError(f"nothing to settle with number {item_id}")
    people = [p["id"] for p in item["persons"]]
    picked = int(choice) if choice.isdigit() else None
    keep = int(choice[5:]) if choice.startswith("keep:") and choice[5:].isdigit() else None
    if choice == "dismiss":
        pass
    elif item["kind"] == "split_name" and choice == "same":
        kept = max(people, key=lambda p: _faces_held(conn, p))
        for other in people:
            if other != kept:
                _merge(conn, other, kept)
    elif item["face"] and keep in people:
        for other in people:
            if other != keep:
                _merge(conn, other, keep)
        _name_face(conn, item["face"], keep, [keep])
    elif item["kind"] == "split_name" and choice == "different":
        for a, b in combinations(people, 2):
            dismiss_merge_suggestion(conn, a, b)
    elif item["face"] and (choice == "none" or picked in people):
        _name_face(conn, item["face"], picked, people)
    else:
        raise ValueError(f"{item['kind']} cannot be answered with {choice!r}")
    conn.execute("DELETE FROM migration_conflicts WHERE id = ?", (item_id,))
    conn.commit()


def _merge(conn: sqlite3.Connection, source: int, target: int) -> None:
    for table in ("global_person_links",):
        conn.execute(f"UPDATE OR IGNORE {table} SET local_person_id = ? WHERE local_person_id = ?", (target, source))
        conn.execute(f"DELETE FROM {table} WHERE local_person_id = ?", (source,))
    conn.execute("INSERT OR IGNORE INTO person_folders SELECT ?, folder_id, membership, primary_folder_path "
                 "FROM person_folders WHERE person_id = ?", (target, source))
    if not merge_persons(conn, source, target):
        raise ValueError("those two cannot be merged")
    _repoint_questions(conn, source, target)


def _repoint_questions(conn: sqlite3.Connection, source: int, target: int) -> None:
    """Questions still open about a merged-away person are now about the one kept."""
    for row in conn.execute("SELECT id, kind, data FROM migration_conflicts").fetchall():
        data = json.loads(row["data"])
        if source not in data.get("persons", []):
            continue
        data["persons"] = list(dict.fromkeys(target if p == source else p for p in data["persons"]))
        one_left = len(data["persons"]) < 2
        # Both names of that face were this one person: nothing is left to ask.
        if one_left and row["kind"] in ("two_names", "face_named_two_ways") and data.get("face"):
            _name_face(conn, data["face"], target, [target])
        if one_left and row["kind"] != "name_against_no":
            conn.execute("DELETE FROM migration_conflicts WHERE id = ?", (row["id"],))
        else:
            conn.execute("UPDATE migration_conflicts SET data = ? WHERE id = ?", (json.dumps(data), row["id"]))
    conn.commit()


def _faces_held(conn: sqlite3.Connection, person_id: int) -> int:
    return conn.execute("SELECT count(*) FROM faces WHERE person_id = ?", (person_id,)).fetchone()[0]


def fold_empty_namesakes(conn: sqlite3.Connection) -> int:
    """A record that holds no face, with the same name as another, is the same person: it was made
    to ask "is this them?" or left behind by a move. Nothing to ask about it."""
    same: dict[tuple[str, str], list[int]] = {}
    for r in conn.execute("SELECT id, name, provider_id FROM persons WHERE name IS NOT NULL ORDER BY id").fetchall():
        same.setdefault((" ".join(r["name"].split()).casefold(), r["provider_id"]), []).append(r["id"])
    folded = 0
    for ids in same.values():
        held = {i: _faces_held(conn, i) for i in ids}
        kept = max(ids, key=held.__getitem__)
        for other in ids:
            if other != kept and held[kept] and not held[other]:
                _merge(conn, other, kept)
                folded += 1
    conn.commit()
    return folded


def _name_face(conn: sqlite3.Connection, face: dict, person: int | None, asked: list[int]) -> None:
    """The face is `person`; with None it is none of `asked`. Either way it is written down, so
    a sort does not undo it."""
    content, provider = face["content_hash"], face["provider_id"]

    def mine(sql: str) -> list[sqlite3.Row]:
        return [r for r in conn.execute(sql, (content, provider)).fetchall() if _same_face(r, face)]

    for table in ("face_assignments", "rejected_matches"):
        for row in mine(f"SELECT * FROM {table} WHERE content_hash = ? AND provider_id = ?"):
            if table == "face_assignments" or row["person_id"] == person:
                conn.execute(f"DELETE FROM {table} WHERE id = ?", (row["id"],))
    values = (content, provider, *(face[c] for c in _BOX), face["frame_no"])

    def record(table: str, who: int, **extra) -> None:
        columns = ("content_hash", "provider_id", *_BOX, "frame_no", "person_id", "created_at", *extra)
        conn.execute(f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
                     (*values, who, time.time(), *extra.values()))

    if person is None:
        for who in asked:
            record("rejected_matches", who)
    else:
        record("face_assignments", person, source="user")
    for row in mine("SELECT faces.* FROM faces JOIN files ON files.id = faces.file_id "
                    "WHERE content_hash = ? AND provider_id = ?"):
        conn.execute("UPDATE faces SET person_id = ? WHERE id = ?", (person, row["id"]))
