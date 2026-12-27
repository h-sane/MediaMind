"""People folders: file counts, a primary folder per person, moving a person's files there,
group pictures, and auto-filing new pictures from opted-in watched folders.

A person is a *name*, everywhere: the same rule teaching uses to pool examples. The primary
folder is kept on the global person(s) of that name (store/global_people.py) as an absolute
path, so it can be in another library or drive. A picture with two or more named people can
only go one place; that choice is a group rule keyed by the set of names (`group_rules`), or
the picture waits for the user. Moves go through core/safety.execute (copy-then-delete, a
manifest), are recorded for undo, and keep the index row when the file stays in its library.
See docs/PEOPLE_FOLDERS_AUTOFILE_PLAN.md.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import Callable

from mediamind.config import LIBRARY_DATA_DIRNAME, global_moves_dir
from mediamind.core import folder_choices, marks, own_moves
from mediamind.core.faces.in_file import is_background
from mediamind.core.faces.teach import name_key
from mediamind.core.fsops import FsOpError, validate_leaf_name
from mediamind.core.hashing import hash_file, is_sampled, same_bytes, same_slices, sampled_hash
from mediamind.core.oplog import append_op_log
from mediamind.core.organize_plan import safe_folder_name
from mediamind.core.safety import FileOp, is_junction, execute as safety_execute
from mediamind.core.scanner import MEDIA_KINDS
from mediamind.store import face_writes, fingerprints, inbox_writes, missing_files, rejected_matches, strangers
from mediamind.store import global_people as gp_store
from mediamind.store.db import open_library_db
from mediamind.store.file_lookup import file_rows_for
from mediamind.core.reachability import same_drive_name
from mediamind.store.face_assignments import ASSIGNMENT_IOU_THRESHOLD
from mediamind.store.pending_repeats import SAME_FACE_SIM, _unit
from mediamind.store.unprocessed import NO_POINT, REASONS, TRIES, list_unprocessed

logger = logging.getLogger(__name__)

# What the app counts as media: everything the scanner reads for faces and copies (pictures, GIFs, videos).
# SQL below spells it with MEDIA_IN so a kind the scanner learns is never left out of a list.
MEDIA_IN = "(" + ", ".join(f"'{k}'" for k in MEDIA_KINDS) + ")"

# A face the user said is not that person does not count as theirs. The No is about that face
# alone: ignoring a stranger the sort had asked about ("Is this Ana?") also records a No to Ana,
# and must not take Ana's own faces out of the file with it.
# For queries over `files fi`, `faces f` and `persons p`.
_OVERLAP = ("(MAX(0, MIN(rm.bbox_x2, f.bbox_x2) - MAX(rm.bbox_x1, f.bbox_x1))"
            " * MAX(0, MIN(rm.bbox_y2, f.bbox_y2) - MAX(rm.bbox_y1, f.bbox_y1)))")
NOT_ANSWERED_NO = f"""NOT (EXISTS (SELECT 1 FROM main.rejected_matches rm
                                WHERE rm.content_hash = fi.content_hash AND rm.person_id = p.id
                                  AND (rm.frame_no IS NULL OR f.frame_no IS NULL OR rm.frame_no = f.frame_no)
                                  AND {_OVERLAP} >= {ASSIGNMENT_IOU_THRESHOLD}
                                      * ((rm.bbox_x2 - rm.bbox_x1) * (rm.bbox_y2 - rm.bbox_y1)
                                         + (f.bbox_x2 - f.bbox_x1) * (f.bbox_y2 - f.bbox_y1) - {_OVERLAP}))
                        AND NOT EXISTS (SELECT 1 FROM main.face_assignments fa
                                        WHERE fa.content_hash = fi.content_hash AND fa.person_id = p.id
                                          AND fa.source = 'user'))"""

# A scanned file listed with faces in it: every one was answered "not a face" earlier.
MARKED_REASON = "Faces were found here, but they were marked \"not a face\". Scan again to bring them back."


# --- counts ---------------------------------------------------------------------------------

def file_stats(conn: sqlite3.Connection, under: str | None = None) -> dict:
    """Pictures and videos in this library (or under one of its folders): sorted (someone in it
    is named), unsorted (it has faces, nobody named yet) and no faces (none were found)."""
    prefix = under.strip("/").replace("\\", "/") + "/" if under and under.strip("/") else None
    rows = conn.execute(
        """
        SELECT fi.path,
               EXISTS(SELECT 1 FROM faces f JOIN persons p ON p.id = f.person_id
                      WHERE f.file_id = fi.id AND p.name IS NOT NULL AND """ + NOT_ANSWERED_NO + """)
               OR EXISTS(SELECT 1 FROM manual_tags t WHERE t.path = fi.path) AS named,
               EXISTS(SELECT 1 FROM faces f WHERE f.file_id = fi.id) AS has_faces
        FROM files fi WHERE fi.kind IN """ + MEDIA_IN + """
          AND NOT EXISTS (SELECT 1 FROM ignored_files ig WHERE ig.content_hash = fi.content_hash)
        """
    ).fetchall()
    no_faces = folder_choices.no_faces_inside(conn.root)  # nobody is looked for there: not "without a face"
    total = sorted_ = unsorted = 0
    for r in rows:
        if no_faces(r["path"]) or prefix and not r["path"].replace("\\", "/").startswith(prefix):
            continue
        total += 1
        if r["named"]:
            sorted_ += 1
        elif r["has_faces"]:
            unsorted += 1
    return {"total": total, "sorted": sorted_, "unsorted": unsorted, "no_faces": total - sorted_ - unsorted}


def no_face_files(conn: sqlite3.Connection, under: str | None = None) -> list[dict]:
    """The pictures and videos without a face (the "no faces" count) that the user hasn't answered
    yet: kept where they are, or added to a person. `scanned`: the scan looked and found none (or
    the user ignored those it found); False when it never got through the file, with the `reason`."""
    prefix = under.strip("/").replace("\\", "/") + "/" if under and under.strip("/") else None
    rows = conn.execute(
        """
        SELECT fi.id, fi.path, fi.kind, fi.size,
               EXISTS (SELECT 1 FROM embeddings e WHERE e.content_hash = fi.content_hash) AS looked,
               EXISTS (SELECT 1 FROM embeddings e WHERE e.content_hash = fi.content_hash AND e.dim > 0) AS found,
               EXISTS (SELECT 1 FROM rejected_face_regions r WHERE r.content_hash = fi.content_hash) AS ignored
        FROM files fi
        WHERE fi.kind IN """ + MEDIA_IN + """ AND NOT EXISTS (SELECT 1 FROM faces f WHERE f.file_id = fi.id)
          AND NOT EXISTS (SELECT 1 FROM no_face_kept k WHERE k.path = fi.path)
          AND NOT EXISTS (SELECT 1 FROM manual_tags t WHERE t.path = fi.path)
          AND NOT EXISTS (SELECT 1 FROM ignored_files ig WHERE ig.content_hash = fi.content_hash)
        ORDER BY fi.path COLLATE NOCASE
        """
    ).fetchall()
    notes = {u.path: u for u in list_unprocessed(conn)} if rows else {}
    no_faces = folder_choices.no_faces_inside(conn.root)
    out = []
    for r in rows:
        if no_faces(r["path"]) or prefix and not r["path"].replace("\\", "/").startswith(prefix):
            continue
        scanned = bool(r["looked"]) and (not r["found"] or bool(r["ignored"]))
        note = None if scanned else notes.get(r["path"])
        out.append({"file_id": r["id"], "path": r["path"], "kind": r["kind"], "size": r["size"], "scanned": scanned,
                    "reason": MARKED_REASON if scanned and r["found"] else "" if scanned
                    else note.message if note else REASONS["interrupted"] if r["looked"] else "",
                    "retry": not scanned and (note is None or (note.reason not in NO_POINT and note.attempts < TRIES))})
    return out


def folder_owner(primaries: dict[str, str], abs_path: Path) -> str | None:
    """The name key of the person whose primary folder holds this file (at any depth; the
    deepest folder wins when one person's folder sits inside another's)."""
    folder = os.path.normcase(str(abs_path.parent))
    best, best_len = None, -1
    for key, primary in primaries.items():
        p = os.path.normcase(primary.rstrip("\\/"))
        if (folder == p or folder.startswith(p + os.sep)) and len(p) > best_len:
            best, best_len = key, len(p)
    return best


def keep_no_face(conn: sqlite3.Connection, paths: list[str]) -> None:
    for path in paths:
        face_writes.keep_no_face(conn, path, time.time())
    conn.commit()


# --- primary folders (by name) --------------------------------------------------------------

def primary_folders(gp_conn: sqlite3.Connection) -> dict[str, str]:
    """name key -> primary folder, for every name that has one."""
    out: dict[str, str] = {}
    for g in gp_store.list_global_persons(gp_conn):
        if g.primary_location:
            out.setdefault(name_key(g.name), g.primary_location)
    return out


def make_person_folder(path: Path) -> Path:
    """Make a person's folder at `path` (the name the user typed, under a folder that exists).
    A folder already there is used as it is; nothing else is created on the way."""
    path = path.expanduser()
    if not path.parent.is_dir():
        raise ValueError(f"The folder to make it in can't be found: {path.parent}")
    if LIBRARY_DATA_DIRNAME in path.parts:
        raise ValueError("That folder is kept by MediaMind; pick another place.")
    try:
        validate_leaf_name(path.name)
    except FsOpError as e:
        raise ValueError(str(e)) from e
    if path.is_dir():
        logger.info("person folder %s already exists; using it", path)
        return path
    if path.exists():
        raise ValueError(f'A file called "{path.name}" is already there.')
    path.mkdir()
    append_op_log({"kind": "new_folder", "path": str(path)})
    logger.info("made person folder %s", path)
    return path


def set_primary_folder(gp_conn: sqlite3.Connection, library_id: str, local_person_id: int, name: str,
                       provider_id: str, path: str | None) -> str | None:
    """Set (or clear) the primary folder of everyone called `name`. `path` must be an existing
    folder; it is stored resolved. Links this library's person to the global person of that name,
    creating it if needed."""
    if path is not None:
        p = Path(path).expanduser()
        if not p.is_dir():
            raise ValueError("Pick a folder that exists.")
        path = str(p.resolve())
    key = name_key(name)
    same = [g for g in gp_store.list_global_persons(gp_conn) if name_key(g.name) == key]
    gid = gp_store.global_for_local(gp_conn, library_id, local_person_id)
    if gid is None:
        gid = same[0].id if same else gp_store.create_global_person(gp_conn, " ".join(name.split()))
        gp_store.link(gp_conn, gid, library_id, local_person_id, provider_id)
    for g in {gid, *(g.id for g in same)}:
        gp_store.set_primary_location(gp_conn, g, path)
    return path


# --- group rules ----------------------------------------------------------------------------

def group_key(names: set[str]) -> str:
    return "|".join(sorted(names))


@dataclass(frozen=True)
class GroupRule:
    dest: str | None  # None: leave these pictures where they are


def settled_groups(gp_conn: sqlite3.Connection) -> set[str]:
    return {r["content_hash"] for r in gp_conn.execute("SELECT content_hash FROM group_settled")}


def settle_groups(gp_conn: sqlite3.Connection, files: list[NamedFile]) -> None:
    inbox_writes.settle_groups(gp_conn, [f.content_hash for f in files if f.content_hash], time.time())
    gp_conn.commit()


class Rules(dict):
    """The group rules by group key, with the folders each group keeps pictures of several of its
    people in (`shared`: resolved group folder -> folders) and the folder picked for a set of
    people who are still asked about each time (`picks`: group key -> folder)."""

    def __init__(self, rules=(), shared: dict[str, list[str]] | None = None, picks: dict[str, str] | None = None) -> None:
        super().__init__(rules)
        self.shared = shared or {}
        self.picks = picks or {}


def group_rules(gp_conn: sqlite3.Connection) -> Rules:
    return Rules({r["key"]: GroupRule(r["dest"]) for r in gp_conn.execute("SELECT key, dest FROM group_rules")},
                 group_folders(gp_conn), group_picks(gp_conn))


def group_picks(gp_conn: sqlite3.Connection) -> dict[str, str]:
    return {r["key"]: r["dest"] for r in gp_conn.execute("SELECT key, dest FROM group_picks")}


def group_folders(gp_conn: sqlite3.Connection) -> dict[str, list[str]]:
    """Resolved group folder -> the folders added for its pictures of several people."""
    out: dict[str, list[str]] = defaultdict(list)
    for r in gp_conn.execute("SELECT scope, path FROM group_folders ORDER BY path"):
        out[_real(r["scope"])].append(r["path"])
    return dict(out)


def common_group(homes: list[str]) -> Path | None:
    """The nearest folder holding all these people's own folders: their group."""
    parents = [str(same_drive_name(Path(h)).parent) for h in homes]
    try:
        return Path(os.path.commonpath(parents)) if parents else None
    except ValueError:  # different drives: no group holds them all
        return None


def shared_for(homes: list[str], shared: dict[str, list[str]]) -> list[tuple[str, str]]:
    """(folder for pictures of several people, its group's folder) for people whose own folders are
    `homes`, the nearest group first: two of one band get the band's and then the whole scene's,
    one of each of two bands only the scene's."""
    at = common_group(homes) if shared else None
    if at is None:
        return []
    return [(path, str(group)) for group in (at, *at.parents) for path in shared.get(_real(str(group)), [])]


def _in_shared(f: "NamedFile", homes: list[str], rules: dict) -> bool:
    """The picture already lies in the folder picked for exactly these people, or in one their
    groups keep such pictures in."""
    if _under(f, getattr(rules, "picks", {}).get(group_key(set(f.names)))):
        return True
    return any(_under(f, path) for path, _ in shared_for(homes, getattr(rules, "shared", {})))


def set_group_rule(gp_conn: sqlite3.Connection, names: list[str], dest: str | None) -> None:
    inbox_writes.upsert_group_rule(
        gp_conn, group_key({name_key(n) for n in names}), ", ".join(sorted(names, key=str.casefold)), dest, time.time())
    gp_conn.commit()


def _subfolders(folder: str) -> list[str]:
    try:
        with os.scandir(folder) as it:
            return [e.path for e in it if not e.name.startswith((".", "$")) and e.is_dir(follow_symlinks=False)]
    except OSError:
        return []


_folders_cache: dict[str, tuple[float, list[str]]] = {}
FOLDERS_CACHE_SECONDS = 300.0


def existing_group_folders(parent: Path, near: list[str] | tuple[str, ...] = (), limit: int = 300) -> list[str]:
    """Folders that already exist under `parent`, so a group picture can go into one made
    earlier (PRISM/OT4) instead of only a new one, plus the folders inside those of them that
    hold one of the pictured people's own folders (`near`): under BANDS, everything in ORBIT and
    COMET for a picture of TANSY and YUCCA. Hidden and system folders are left out.

    Only those second-level folders are read: a listing also returns every file, and reading
    all 34 group folders under a BANDS folder on a NAS took over a minute (2026-10-12)."""
    key = os.path.normcase(str(parent)) + "|" + "|".join(sorted(os.path.normcase(n) for n in near))
    hit = _folders_cache.get(key)
    if hit is not None and time.monotonic() - hit[0] < FOLDERS_CACHE_SECONDS:
        return hit[1]
    first = _subfolders(str(parent))
    homes = [_real(n) for n in near]

    def holds_someone(folder: str) -> bool:
        d = _real(folder).rstrip(os.sep) + os.sep
        return any(h.startswith(d) and h != d.rstrip(os.sep) for h in homes)

    deeper = [f for f in first if holds_someone(f)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        second = [p for sub in pool.map(_subfolders, deeper) for p in sub]
    result = sorted((first + second)[:limit], key=str.casefold)
    _folders_cache[key] = (time.monotonic(), result)
    return result


def forget_group_folders() -> None:
    """A folder was made or filled through MediaMind: the next listing reads the disk again."""
    _folders_cache.clear()


def default_group_parent(primaries: list[str], file_abs: Path) -> Path:
    """Where a new group folder goes: beside the people's own folders (PRISM\\KESTREL and
    PRISM\\WILLOW give PRISM), else next to the picture."""
    parents = [_parent(p) for p in primaries]
    if parents:
        try:
            return Path(os.path.commonpath(parents))
        except ValueError:  # different drives
            return Path(parents[0])
    return file_abs.parent


@lru_cache(maxsize=4096)
def _parent(folder: str) -> str:
    """The folder holding a person's folder: a few hundred people, asked for by thousands of
    group pictures (0.5 s of Group pictures at 20,000 files when worked out each time)."""
    return str(Path(folder).parent)


# --- who is in which file -------------------------------------------------------------------

@dataclass(frozen=True)
class NamedFile:
    library_id: str
    library_root: Path
    file_id: int
    path: str            # library-relative
    names: dict[str, str]  # name key -> display name
    size: int = 0
    content_hash: str | None = None
    kind: str = "image"
    held: tuple["HeldFace", ...] = ()  # other faces in the file that still need the user

    @property
    def abs_path(self) -> Path:
        return self.library_root / self.path


@dataclass(frozen=True)
class HeldFace:
    """A face nobody named in a file where someone is named, that is big enough to be a person
    in the shot (not a background face) and not a stranger (store/strangers.py). `suggestion` is who the sort doubts it is: None when it
    has no open question, "" when the question is about someone with no name yet."""
    face_id: int
    width: float
    suggestion: str | None = None


def _held_faces(conn: sqlite3.Connection, file_ids: list[int]) -> dict[int, tuple[HeldFace, ...]]:
    # The faces by key from the whole index's tables (main.): these files are this folder's, and
    # the folder's views of faces and people would list its files and people again for every face
    # (2.4 s for 17,000 named files at 20,000; docs/WHOS_WHO_SPEED.md).
    names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM main.persons")}
    held: dict[int, list[HeldFace]] = {}
    for i in range(0, len(file_ids), 900):
        part = file_ids[i:i + 900]
        marks = ",".join("?" * len(part))
        rows = conn.execute(
            f"""SELECT f.id, f.file_id, f.frame_no, f.bbox_x2 - f.bbox_x1 AS w, f.person_id, f.provider_id,
                       f.bbox_x1, f.bbox_y1, f.bbox_x2, f.bbox_y2, fi.content_hash
                FROM main.faces f JOIN main.files fi ON fi.id = f.file_id
                WHERE f.file_id IN ({marks})""", part).fetchall()
        # The likeliest open question about each face, named as the folder's people are.
        suggestion: dict[int, tuple[float, str]] = {}
        for q in conn.execute(
                f"""SELECT pm.face_id, pm.person_id, pm.confidence FROM pending_matches pm
                    JOIN main.faces f ON f.id = pm.face_id
                    WHERE f.file_id IN ({marks}) AND pm.decision IS NULL""", part):
            if q["person_id"] in names and (q["face_id"] not in suggestion
                                            or q["confidence"] > suggestion[q["face_id"]][0]):
                suggestion[q["face_id"]] = (q["confidence"], names[q["person_id"]] or "")
        frames: dict[tuple[int, int], list[float]] = {}
        for r in rows:
            frames.setdefault((r["file_id"], r["frame_no"]), []).append(r["w"])
        for ws in frames.values():
            ws.sort(reverse=True)
        named: dict[int, list[int]] = {}  # file -> its named faces
        person = {r["id"]: r["person_id"] for r in rows}
        for r in rows:
            if names.get(r["person_id"]) is not None:
                named.setdefault(r["file_id"], []).append(r["id"])
        unnamed = [r for r in rows if names.get(r["person_id"]) is None
                   and not is_background(r["w"], frames[(r["file_id"], r["frame_no"])])]
        # Embeddings only where a face is compared: an unnamed face and the named faces of its file.
        wanted = sorted({r["id"] for r in unnamed if r["file_id"] in named}
                        | {f for r in unnamed for f in named.get(r["file_id"], ())})
        units = {r["id"]: _unit(r["embedding"]) for r in conn.execute(
            "SELECT id, embedding FROM main.faces WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(wanted),))} if wanted else {}
        said_no = {p: rejected_matches.load_for(conn, p, {r["content_hash"] for r in unnamed if r["provider_id"] == p})
                   for p in {r["provider_id"] for r in unnamed}}
        for r in unnamed:
            # A face that looks like someone already named in this file is that person again
            # (another frame, another angle), not someone else, unless the user said it is not them.
            look = units.get(r["id"])
            box = (r["bbox_x1"], r["bbox_y1"], r["bbox_x2"], r["bbox_y2"])
            if look is not None and any(
                    units[f].shape == look.shape and float(look @ units[f]) >= SAME_FACE_SIM
                    and not rejected_matches.is_rejected(said_no[r["provider_id"]], r["content_hash"], box,
                                                         person[f], r["frame_no"])
                    for f in named.get(r["file_id"], ()) if f in units):
                continue
            doubt = suggestion[r["id"]][1] if r["id"] in suggestion else None
            # The sort's best guess is someone already in this file: that is them again (another
            # frame, another picture of a collage), and Review no longer asks about it. In a replay
            # of the answers it was right 506 of 513 times across frames, 15 of 17 side by side.
            if doubt and any(name_key(names[person[f]]) == name_key(doubt) for f in named.get(r["file_id"], ())):
                continue
            held.setdefault(r["file_id"], []).append(HeldFace(r["id"], r["w"], doubt))
    passing = strangers.strangers(conn, [h.face_id for faces in held.values() for h in faces])
    kept = {k: tuple(h for h in v if h.face_id not in passing) for k, v in held.items()}
    return {k: v for k, v in kept.items() if v}


_NAMED_TTL_SECONDS = 2.0
_named_lock = threading.Lock()
_named_cache: dict[str, tuple[float, tuple[int, int], list["NamedFile"]]] = {}
_named_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
_named_epoch: dict[str, int] = defaultdict(int)


def forget_named_files(library_id: str | None = None) -> None:
    """A write touched this library (None: any library): the next read works the files out again."""
    with _named_lock:
        # _named_locks has every library ever read, one being read right now included.
        for key in list(_named_locks) if library_id is None else [library_id]:
            _named_epoch[key] += 1


def _named_files(conn: sqlite3.Connection, library_id: str, root: Path, file_ids: list[int] | None = None) -> list[NamedFile]:
    """Every file with a named person in it. A page refresh asks for this from a dozen endpoints
    at once (0.5 s each on 30,000 faces, 10 s when they queue), so one answer is shared for a
    couple of seconds and dropped at the next write (`forget_named_files`)."""
    if file_ids is not None:
        return _read_named_files(conn, library_id, root, file_ids)
    with _named_locks[library_id]:  # one reader works it out, the rest take its answer
        with _named_lock:
            epoch = (_named_epoch[library_id], marks.at(marks.WRITTEN))
            hit = _named_cache.get(library_id)
        if hit is not None and hit[1] == epoch and time.monotonic() - hit[0] < _NAMED_TTL_SECONDS:
            return list(hit[2])
        files = _read_named_files(conn, library_id, root, None)
        _named_cache[library_id] = (time.monotonic(), epoch, files)
        return list(files)


def _read_named_files(conn: sqlite3.Connection, library_id: str, root: Path, file_ids: list[int] | None = None) -> list[NamedFile]:
    # Only faces the user has not said No to for that person count (NOT_ANSWERED_NO). The files are the
    # folder's; their faces and people by key from the whole index (main.), as in _held_faces.
    sql = """SELECT fi.id, fi.path, fi.size, fi.content_hash, fi.kind, p.name FROM files fi
             CROSS JOIN main.faces f ON f.file_id = fi.id CROSS JOIN main.persons p ON p.id = f.person_id
             WHERE p.name IS NOT NULL AND """ + NOT_ANSWERED_NO
    if file_ids is None:
        queries = [(sql, ())]
    else:  # chunked: a big import must stay under SQLite's limit on query parameters
        queries = [(sql + " AND fi.id IN (%s)" % ",".join("?" * len(part)), tuple(part))
                   for part in (file_ids[i:i + 900] for i in range(0, len(file_ids), 900))]
    by_file: dict[int, NamedFile] = {}
    away = missing_files.waiting.get(str(root), ())
    shown: dict[str, tuple[str, str]] = {}  # name as stored -> (name key, name as shown): a few hundred names, 40,000 rows
    for q, params in queries:
        for r in conn.execute(q, params):
            if away and (r["id"], r["path"]) in away:
                continue
            nf = by_file.get(r["id"])
            if nf is None:
                nf = by_file[r["id"]] = NamedFile(library_id, root, r["id"], r["path"], {}, r["size"] or 0,
                                                  r["content_hash"], r["kind"])
            name = r["name"]
            if name not in shown:
                shown[name] = (name_key(name), " ".join(name.split()))
            key, display = shown[name]
            nf.names.setdefault(key, display)
    held = _held_faces(conn, list(by_file))
    return [replace(nf, held=held[fid]) if fid in held else nf for fid, nf in by_file.items()]


@lru_cache(maxsize=4096)
def _real(folder: str) -> str:
    """A folder resolved once (mapped drive -> UNC, symlinks), normalised for comparing.
    Resolving every file instead cost a network round-trip per picture on a NAS."""
    try:
        folder = str(same_drive_name(Path(folder)))
    except OSError:
        pass
    return os.path.normcase(os.path.normpath(folder))


def _under(f: NamedFile, folder: str | None) -> bool:
    # ponytail: roots and folders are resolved once per process; a drive remapped while the
    # engine runs keeps its old resolution until restart.
    if not folder:
        return False
    path = _file_path(str(f.library_root), f.path)
    d = _real(folder)
    return path == d or path.startswith(d.rstrip(os.sep) + os.sep)


@lru_cache(maxsize=262144)
def _file_path(root: str, rel: str) -> str:
    """A file's full path, normalised like `_real` (worked out once: a Move page asks for it
    once per file and person folder, millions of times on a big library)."""
    return os.path.normcase(os.path.normpath(os.path.join(_real(root), rel)))


def _folders_holding(path: str):
    """`path` and every folder above it, normalised like `_real`."""
    while True:
        yield path
        up = os.path.dirname(path)
        if up == path:
            return
        path = up


@dataclass(frozen=True)
class Placement:
    file: NamedFile
    dest: str
    existing: str = ""  # the identical file already in dest (already_there)


@dataclass(frozen=True)
class GroupQuestion:
    file: NamedFile
    primaries: dict[str, str]  # name key -> primary folder, for the people who have one
    new_folder_parent: Path


def classify(files: list[NamedFile], primaries: dict[str, str], rules: dict[str, GroupRule],
             *, only_name: str | None = None, settled: set[str] | frozenset[str] = frozenset(),
             ) -> tuple[list[Placement], list[GroupQuestion]]:
    """Where each file goes. One named person (and no other face that needs the user): their primary folder. Two or more: the group's
    rule, else a question, whether or not anyone in it has a folder yet. Files already
    in their destination (or in any of their people's folders, for a question) are left out,
    and so are group pictures the user already placed (`settled` content hashes)."""
    moves: list[Placement] = []
    questions: list[GroupQuestion] = []
    for f in files:
        if only_name is not None and only_name not in f.names:
            continue
        if len(f.names) > 1 and f.content_hash in settled:
            continue
        if len(f.names) == 1:
            if f.held:  # someone else may be in it: the user decides first
                continue
            dest = primaries.get(next(iter(f.names)))
            if dest and not _under(f, dest):
                moves.append(Placement(f, dest))
            continue
        rule = rules.get(group_key(set(f.names)))
        if rule is not None:
            if rule.dest and not _under(f, rule.dest):
                moves.append(Placement(f, rule.dest))
            continue
        mine = {k: primaries[k] for k in f.names if k in primaries}
        if not any(_under(f, d) for d in mine.values()) and not _in_shared(f, list(mine.values()), rules):
            questions.append(GroupQuestion(f, mine, default_group_parent(list(mine.values()), f.abs_path)))
    return moves, questions


Progress = Callable[[int, int, str], None]  # (done, total, what is being looked at)


def scope(root: Path, under: str | None = None) -> str:
    """The folder a move is asked from: the library, or one of its folders."""
    return os.path.join(str(root), under.strip("/\\")) if under and under.strip("/\\") else str(root)


def inside(path: str, folder: str) -> bool:
    """`path` is strictly below `folder`."""
    return _real(path).startswith(_real(folder).rstrip(os.sep) + os.sep)


def within(path: str, folder: str) -> bool:
    """`path` is `folder` itself or below it."""
    return _real(path) == _real(folder) or inside(path, folder)


# --- moves out of a people folder wait for the user ------------------------------------------

def confirmed_moves(gp_conn: sqlite3.Connection, conn: sqlite3.Connection) -> set[tuple[str, str]]:
    """(content_hash, name key) of files the user vouched for: confirmed for a move
    (`confirm_moves`), or a face the user named themselves in Who's who."""
    out = {(r["content_hash"], r["name_key"]) for r in gp_conn.execute("SELECT content_hash, name_key FROM move_confirmed")}
    for r in conn.execute("""SELECT DISTINCT fa.content_hash, p.name FROM face_assignments fa
                             JOIN persons p ON p.id = fa.person_id
                             WHERE fa.source = 'user' AND p.name IS NOT NULL"""):
        out.add((r["content_hash"], name_key(r["name"])))
    return out


def confirm_moves(gp_conn: sqlite3.Connection, files: list[NamedFile], key: str) -> int:
    """The user looked at these files of `key` and said they may move to that person's folder."""
    pairs = [(f.content_hash, key) for f in files if f.content_hash and key in f.names]
    inbox_writes.confirm_moves(gp_conn, pairs, time.time())
    gp_conn.commit()
    return len(pairs)


def leaves(m: Placement, root: Path) -> bool:
    """The move carries a picture of one person out of the folder `root` (to their folder elsewhere)."""
    return len(m.file.names) == 1 and not within(m.dest, str(root))


def waiting_confirm(moves: list[Placement], root: Path, confirmed: set[tuple[str, str]],
                    ) -> tuple[list[Placement], list[Placement]]:
    """(moves that may go, moves that wait for the user). In a people folder a picture of
    someone whose own folder is elsewhere (a guest: a member of another group in a group
    folder) leaves only once the user has looked at it, since the sort's name alone could
    carry a member's picture out of their group. Group pictures follow the user's own rule."""
    ok, waiting = [], []
    for m in moves:
        if leaves(m, root) and (m.file.content_hash, next(iter(m.file.names))) not in confirmed:
            waiting.append(m)
        else:
            ok.append(m)
    return ok, waiting


@lru_cache(maxsize=4096)
def _spelled(folder: str) -> str:
    """Like _real, but not case-folded: the names keep their own spelling."""
    return os.path.normpath(str(same_drive_name(Path(folder))))


def homes_in(root: Path, primaries: dict[str, str]) -> list[str]:
    """People's own folders strictly inside the folder `root`, library-relative with "/". The
    page leaves out what is in them: those files are already home, in another place on disk."""
    base = _spelled(str(root))
    out = set()
    for p in primaries.values():
        if inside(p, str(root)):
            out.add(os.path.relpath(_spelled(p), base).replace(os.sep, "/"))
    return sorted(out, key=str.casefold)


def loose(files: list[NamedFile], primaries: dict[str, str], folder: str) -> list[NamedFile]:
    """The files of `folder` that a move asked from it may take: those not already inside a
    person's own folder further down. Someone's folder inside BANDS keeps what is in it."""
    homes = {_real(p) for p in primaries.values() if inside(p, folder)}
    out = []
    for f in files:
        if not _under(f, folder):
            continue
        # Same test as _under(f, home) for every home, but one walk up the file's folders
        # instead of a comparison per person: 20,000 files x 500 people took 9 s.
        if homes and any(d in homes for d in _folders_holding(_file_path(str(f.library_root), f.path))):
            continue
        out.append(f)
    return out


def inbox_plan(gp_conn: sqlite3.Connection, conn: sqlite3.Connection, library_id: str, root: Path,
               only_name: str | None = None, under: str | None = None) -> tuple[list[Placement], list[GroupQuestion]]:
    """Where the named files of the folder the user is in go, from its own index alone: a move
    never takes files from anywhere else. `only_name`: one person's files."""
    primaries = primary_folders(gp_conn)
    files = loose(_named_files(conn, library_id, root), primaries, scope(root, under))
    return classify(files, primaries, group_rules(gp_conn),
                    only_name=name_key(only_name) if only_name else None, settled=settled_groups(gp_conn))


GROUP_STATES = ("waiting", "answered", "rule", "no_folder")  # no_folder: always empty, kept for the app


def group_state(f: NamedFile, primaries: dict[str, str], rules: dict[str, GroupRule], settled: set[str]) -> str | None:
    """Where a picture of two or more named people stands, as `classify` sees it; None when it
    is already in one of their own folders (or in the folder picked for them or their group):
      waiting    a question in Group pictures
      answered   the user answered it, or a rule they saved answered it: it stays where it is
      rule       a saved rule moves it, with the next Move"""
    if len(f.names) < 2:
        return None
    mine = [primaries[k] for k in f.names if k in primaries]
    if any(_under(f, d) for d in mine):
        return None
    rule = rules.get(group_key(set(f.names)))
    if rule is None and _in_shared(f, mine, rules):
        return None
    if f.content_hash in settled or (rule is not None and not rule.dest):
        return "answered"
    if rule is not None:
        return "answered" if _under(f, rule.dest) else "rule"
    return "waiting"


def ask_again(gp_conn: sqlite3.Connection, files: list[NamedFile]) -> tuple[int, int]:
    """Forget the answers to these group pictures, and the rules saved for exactly their people,
    so each is asked about again in Group pictures. Moves nothing. (pictures, rules) forgotten."""
    groups = [f for f in files if len(f.names) > 1]
    hashes = sorted({f.content_hash for f in groups if f.content_hash})
    inbox_writes.unsettle_groups(gp_conn, hashes)
    rules = inbox_writes.drop_group_rules(gp_conn, sorted({group_key(set(f.names)) for f in groups}))
    gp_conn.commit()
    return len(groups), rules


def library_questions(gp_conn: sqlite3.Connection, conn: sqlite3.Connection, library_id: str, root: Path) -> list[GroupQuestion]:
    _, questions = classify(_named_files(conn, library_id, root), primary_folders(gp_conn), group_rules(gp_conn),
                            settled=settled_groups(gp_conn))
    return questions



# --- why files still lie in a folder ----------------------------------------------------------

HERE_REASONS = ("home", "ready", "ready_elsewhere", "confirm", "check", "no_folder", "groups_waiting",
                "groups_no_folder",  # always 0, kept for the app
                "groups_kept", "added_no_move", "unnamed", "no_faces", "kept", "copies", "ignored")


def _why_here(f: NamedFile, primaries: dict[str, str], rules: dict[str, GroupRule], settled: set[str],
              moves_to: Callable[[str], bool], waits: Callable[[NamedFile, str], bool] = lambda f, d: False) -> str:
    """The reason a named file is still where it is: `classify`'s rules, one answer per file."""
    if len(f.names) == 1:
        dest = primaries.get(next(iter(f.names)))
        if dest and _under(f, dest):
            return "home"
        if f.held:
            return "check"
        if not dest:
            return "no_folder"
        if waits(f, dest):
            return "confirm"
        return "ready" if moves_to(dest) else "ready_elsewhere"
    mine = [primaries[k] for k in f.names if k in primaries]
    if any(_under(f, d) for d in mine):
        return "home"
    rule = rules.get(group_key(set(f.names)))
    if rule is None and _in_shared(f, mine, rules):
        return "home"
    if f.content_hash in settled or (rule is not None and not rule.dest):
        return "groups_kept"
    if rule is not None:
        if _under(f, rule.dest):
            return "home"
        return "ready" if moves_to(rule.dest) else "ready_elsewhere"
    return "groups_waiting"


def _dest_of(f: NamedFile, primaries: dict[str, str], rules: dict[str, GroupRule]) -> str:
    """Where a file `_why_here` calls ready goes."""
    return primaries[next(iter(f.names))] if len(f.names) == 1 else rules[group_key(set(f.names))].dest


def here_breakdown(gp_conn: sqlite3.Connection, conn: sqlite3.Connection, library_id: str, root: Path,
                   under: str | None = None, *, inbox: bool = False) -> dict:
    """Every picture and video lying in the folder itself (not in a folder below it), and why
    each one is still there. "Sorted" only says someone in a file is named; this says whether
    it is in its place. `files` is how many lie there; the other keys add up to it:
      home             in its place: this folder is the person's own folder
      ready            Move takes it, into a person's folder (or a group's) inside this folder
      ready_elsewhere  its folder is outside this one: only that person's own Move takes it
                       (an inbox moves everything, so it has none of these)
      confirm          its person's folder is outside this folder and the user hasn't looked at
                       it yet (waiting_confirm); never in an inbox
      check            another face in it needs the user first
      no_folder        its one person has no folder yet
      groups_waiting   a group picture waiting for the user's choice
      groups_kept      a group picture the user said to leave here (or answered already)
      added_no_move    no face; the user added it to a person, which labels it but doesn't move it
      unnamed          it has faces, nobody named
      no_faces         no face found, not answered yet
      kept             no face found, the user kept it here
      copies           would be ready, but its folder has an exact copy: answered on Duplicates
      ignored          a file the user ignored (Who's who, Ignored)"""
    from mediamind.core import move_copies

    folder = (under or "").strip("/\\").replace("\\", "/").casefold()

    no_faces = folder_choices.no_faces_inside(root)

    def lies_here(path: str) -> bool:
        return not no_faces(path) and path.replace("\\", "/").rpartition("/")[0].casefold() == folder

    rows = [r for r in conn.execute(
        """SELECT fi.id, fi.path,
                  EXISTS(SELECT 1 FROM faces f WHERE f.file_id = fi.id) AS has_faces,
                  EXISTS(SELECT 1 FROM manual_tags t WHERE t.path = fi.path) AS tagged,
                  EXISTS(SELECT 1 FROM no_face_kept k WHERE k.path = fi.path) AS kept,
                  EXISTS(SELECT 1 FROM ignored_files ig WHERE ig.content_hash = fi.content_hash) AS ignored
           FROM files fi WHERE fi.kind IN """ + MEDIA_IN) if lies_here(r["path"])]
    out = {"files": len(rows)} | dict.fromkeys(HERE_REASONS, 0)
    if not rows:
        return out
    primaries, rules, settled = primary_folders(gp_conn), group_rules(gp_conn), settled_groups(gp_conn)
    named = {f.file_id: f for f in _named_files(conn, library_id, root)}
    here = scope(root, under)
    moves_to = (lambda dest: True) if inbox else (lambda dest: inside(dest, here))
    confirmed = set() if inbox else confirmed_moves(gp_conn, conn)

    def waits(f: NamedFile, dest: str) -> bool:
        return not inbox and not within(dest, str(root)) and (f.content_hash, next(iter(f.names))) not in confirmed

    going: list[tuple[str, Placement]] = []
    for r in rows:
        f = named.get(r["id"])
        if f is not None:
            reason = _why_here(f, primaries, rules, settled, moves_to, waits)
            if reason.startswith("ready"):
                going.append((reason, Placement(f, _dest_of(f, primaries, rules))))
        elif r["ignored"]:
            reason = "ignored"
        elif r["tagged"]:
            reason = "added_no_move"
        elif r["has_faces"]:
            reason = "unnamed"
        else:
            reason = "kept" if r["kept"] else "no_faces"
        out[reason] += 1
    copies = move_copies.listed(gp_conn, conn, root, [m for _, m in going])
    for reason, m in going:
        if m.file.path in copies:
            out[reason] -= 1
            out["copies"] += 1
    return out

def loose_by_folder(gp_conn: sqlite3.Connection, conn: sqlite3.Connection, library_id: str, root: Path,
                    *, inbox: bool = False) -> dict[str, dict]:
    """`here_breakdown` for every folder of the library at once, from one read of the index
    (Suggestions' to-do list asks this of every watched folder). Folder under the library, with
    "/" and its own spelling ("" for the top) -> that folder's breakdown. A folder with no
    picture or video lying in it is left out."""
    from mediamind.core import move_copies

    rows = conn.execute(
        """SELECT fi.id, fi.path,
                  EXISTS(SELECT 1 FROM faces f WHERE f.file_id = fi.id) AS has_faces,
                  EXISTS(SELECT 1 FROM manual_tags t WHERE t.path = fi.path) AS tagged,
                  EXISTS(SELECT 1 FROM no_face_kept k WHERE k.path = fi.path) AS kept,
                  EXISTS(SELECT 1 FROM ignored_files ig WHERE ig.content_hash = fi.content_hash) AS ignored
           FROM files fi WHERE fi.kind IN """ + MEDIA_IN).fetchall()
    if not rows:
        return {}
    primaries, rules, settled = primary_folders(gp_conn), group_rules(gp_conn), settled_groups(gp_conn)
    named = {f.file_id: f for f in _named_files(conn, library_id, root)}
    confirmed = set() if inbox else confirmed_moves(gp_conn, conn)

    def waits(f: NamedFile, dest: str) -> bool:  # as in here_breakdown: a guest not confirmed yet
        return not inbox and not within(dest, str(root)) and (f.content_hash, next(iter(f.names))) not in confirmed

    spelled: dict[str, str] = {}  # case-folded folder -> the first spelling seen
    out: dict[str, dict] = {}
    inside_here: dict[tuple[str, str], bool] = {}
    no_faces = folder_choices.no_faces_inside(root)
    going: list[tuple[dict, str, Placement]] = []

    for r in rows:
        if no_faces(r["path"]):
            continue
        under = r["path"].replace("\\", "/").rpartition("/")[0]
        key = under.casefold()
        name = spelled.setdefault(key, under)
        part = out.get(name)
        if part is None:
            part = out[name] = {"files": 0} | dict.fromkeys(HERE_REASONS, 0)
        part["files"] += 1
        f = named.get(r["id"])
        if f is not None:
            def moves_to(dest: str, _key=key, _under=under) -> bool:
                if inbox:
                    return True
                if (_key, dest) not in inside_here:
                    inside_here[(_key, dest)] = inside(dest, scope(root, _under))
                return inside_here[(_key, dest)]
            reason = _why_here(f, primaries, rules, settled, moves_to, waits)
            if reason.startswith("ready"):
                going.append((part, reason, Placement(f, _dest_of(f, primaries, rules))))
        elif r["ignored"]:
            reason = "ignored"
        elif r["tagged"]:
            reason = "added_no_move"
        elif r["has_faces"]:
            reason = "unnamed"
        else:
            reason = "kept" if r["kept"] else "no_faces"
        part[reason] = part.get(reason, 0) + 1
    copies = move_copies.listed(gp_conn, conn, root, [m for _, _, m in going])
    for part, reason, m in going:
        if m.file.path in copies:
            part[reason] -= 1
            part["copies"] += 1
    return out


# --- already in the destination -----------------------------------------------------------

def _sizes_under(folder: str) -> dict[int, list[str]]:
    """size -> files anywhere under `folder`, from one listing per folder (on Windows the size
    comes with the listing, so no file is opened)."""
    out: dict[int, list[str]] = {}
    stack = [folder]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False) and not is_junction(e):
                            stack.append(e.path)
                        elif e.is_file():
                            out.setdefault(e.stat().st_size, []).append(e.path)
                    except OSError:
                        continue
        except OSError:
            continue
    return out


def _same_content(path: str, f: NamedFile) -> bool:
    try:
        if f.content_hash and is_sampled(f.content_hash):
            return sampled_hash(Path(path), f.size) == f.content_hash
        return hash_file(Path(path)) == (f.content_hash or hash_file(f.abs_path))
    except OSError:
        return False


def _same_slices(path: str, f: NamedFile) -> bool:
    try:
        return f.abs_path.stat().st_size == f.size and same_slices(Path(path), f.abs_path, f.size)
    except OSError:
        return False


def unchanged(f: NamedFile) -> bool:
    """The file on disk still holds the bytes the index recorded (checked before deleting it)."""
    try:
        return f.abs_path.stat().st_size == f.size and _same_content(str(f.abs_path), f)
    except OSError:
        return False


def safe_to_remove(p: Placement, deadline: float | None = None,
                   listings: dict[str, dict[int, list[str]]] | None = None) -> bool:
    """`p`'s file is unchanged and a copy of it is in its destination, byte for byte: both files are read
    through (already_there only compared slices). TimeoutError past `deadline`."""
    f = p.file
    if not unchanged(f):
        return False
    try:
        listings = {} if listings is None else listings
        if p.dest not in listings:
            listings[p.dest] = _sizes_under(p.dest)
        return any(same_bytes(f.abs_path, Path(other), deadline) for other in listings[p.dest].get(f.size, ()))
    except TimeoutError:
        raise
    except OSError:
        return False


def already_there(moves: list[Placement], on_progress: Progress | None = None,
                  ) -> tuple[list[Placement], list[Placement]]:
    """Split off the moves whose identical file (same size, same content) is already somewhere
    in the destination folder: moving them would only make a second copy there. They stay where
    they are; removing copies is the duplicate finder's job. Only same-size files are read, and of
    those only slices: a file wrongly left behind is shown to the user next to its twin."""
    by_dest: dict[str, list[Placement]] = {}
    for m in moves:
        by_dest.setdefault(m.dest, []).append(m)
    keep: list[Placement] = []
    there: list[Placement] = []
    started = time.perf_counter()
    # Listings and slices are short waits on a slow drive, and those overlap.
    with ThreadPoolExecutor(8) as pool:
        sizes = dict(zip(by_dest, pool.map(_sizes_under, by_dest)))
        listed = time.perf_counter()

        def twin(m: Placement) -> str | None:
            return next((p for p in sizes[m.dest].get(m.file.size, ()) if _same_slices(p, m.file)), None) if m.file.size > 0 else None

        order = [m for ms in by_dest.values() for m in ms]
        for done, (m, same) in enumerate(zip(order, pool.map(twin, order)), 1):
            if on_progress is not None:
                on_progress(done, len(moves), Path(m.file.path).name)
            if same is None:
                keep.append(m)
            else:
                there.append(replace(m, existing=same))
    logger.info("already there: %d of %d file(s); %d folder(s) listed in %.2f s, compared in %.2f s", len(there), len(moves),
                len(by_dest), listed - started, time.perf_counter() - listed)
    return keep, there


def copies_out(there: list[Placement]) -> list[dict]:
    """The pairs the app compares: the file still waiting and the identical one already filed."""
    return [{"library_id": m.file.library_id, "path": m.file.path, "abs_path": str(m.file.abs_path),
             "folder": m.dest, "existing": m.existing} for m in there]


# --- moving ---------------------------------------------------------------------------------

def plan_hash(moves: list[Placement]) -> str:
    import hashlib

    h = hashlib.sha256()
    for lib, fid, dest in sorted((m.file.library_id, m.file.file_id, m.dest) for m in moves):
        h.update(f"{lib}\0{fid}\0{dest}\n".encode("utf-8"))
    return h.hexdigest()


INDEX_EVERY_S = 10.0  # how far the index may be behind the files during a move (every commit makes pages read again)


def execute_moves(
    gp_conn: sqlite3.Connection,
    registry,
    moves: list[Placement],
    *,
    label: str,
    on_progress: Callable[[int, int], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> dict:
    """Move the files (copy-then-delete, manifest), the index following
    within seconds (core/reindex.py): a file
    that stayed inside its library keeps its row (and faces) at the new path; one that left takes
    its names along to the library it arrived in, which indexes it at once. Recorded as one
    undoable move.

    Cancelled part-way, it puts back what it already moved (the same copy-then-delete, with its
    own manifest), the index with it, and removes the folders it created if they are empty again:
    a cancel never leaves a half-done move behind. A file that can't go back (its old
    place taken, the drive gone) stays where it arrived, indexed there, and is reported."""
    from mediamind.core.reindex import reindex_moved

    ops = [FileOp(source=m.file.abs_path, dest_folder=Path(m.dest), mode="move") for m in moves]
    created: list[str] = []  # every folder this makes, parents first, to remove again on a cancel
    for d in sorted({m.dest for m in moves}):
        missing = []
        p = Path(d)
        while not p.exists() and p.parent != p:
            missing.append(str(p))
            p = p.parent
        created += [x for x in reversed(missing) if x not in created]
    for d in {m.dest for m in moves}:
        Path(d).mkdir(parents=True, exist_ok=True)
    manifest_path = global_moves_dir() / "manifests" / f"{time.strftime('%Y%m%d-%H%M%S')}_{label}.csv"
    t_files = time.perf_counter()
    if on_progress is not None:
        on_progress(0, len(ops))  # the first file may take a while on a slow drive
    index_s = 0.0
    waiting: list[tuple[str, str]] = []  # moved, and not yet in the index at their new place
    looked = time.perf_counter()
    places: list[Path] = []

    def expect(path: Path) -> None:
        places.append(path)
        own_moves.expect(path)

    def follow(pairs: list[tuple[str, str]], tries: int = 4) -> None:
        """The index and the fingerprints follow these files. A background job holding the index
        delays that, never fails it: the files are already where they go."""
        nonlocal index_s
        started = time.perf_counter()
        for attempt in range(tries):
            try:
                reindex_moved(registry, pairs)
                fingerprints.move_paths(gp_conn, pairs, registry.list())
                break
            except sqlite3.OperationalError as e:
                if "locked" not in str(e) or attempt == tries - 1:
                    if tries > 1:
                        own_moves.forget(d for _, d in pairs)  # the watcher takes them in instead
                    raise
                logger.warning("Index busy after moving %d file(s); trying again (%d/%d)", len(pairs), attempt + 1, tries - 1)
        index_s += time.perf_counter() - started

    def landed(source: str, dest: str) -> None:
        nonlocal looked
        waiting.append((source, dest))
        if time.perf_counter() - looked < INDEX_EVERY_S:
            return
        try:
            follow(waiting, tries=1)
            waiting.clear()
        except Exception:  # the move goes on; the end tries again and says so if it can't
            gp_conn.rollback()
            logger.warning("Index not updated during a move; %d file(s) follow a little later", len(waiting), exc_info=True)
        looked = time.perf_counter()

    report = safety_execute(ops, manifest_path=manifest_path, on_progress=on_progress, should_cancel=should_cancel,
                            on_place=expect, on_moved=landed)
    if waiting:
        follow(waiting)

    by_source = {os.path.normcase(str(m.file.abs_path)): m for m in moves}
    arrived = {os.path.normcase(e.source): e.destination for e in report.entries if e.action == "moved"}
    cancelled = should_cancel is not None and should_cancel()
    arrived_count = len(arrived)
    rolled_back = 0
    rollback_errors: list[str] = []
    if cancelled and arrived:
        back_ops = [FileOp(source=Path(dest), dest_folder=Path(src).parent, mode="move") for src, dest in
                    ((by_source[k].file.abs_path, d) for k, d in arrived.items() if k in by_source)]
        back = safety_execute(back_ops, manifest_path=manifest_path.with_name(manifest_path.stem + "_cancelled.csv"),
                              on_place=expect)
        returned = {os.path.normcase(e.source): e.destination for e in back.entries if e.action == "moved"}
        rollback_errors = [e.error for e in back.entries if e.action == "error"][:5]
        for k, dest in list(arrived.items()):
            home = returned.get(os.path.normcase(dest))
            if home is None:
                continue
            rolled_back += 1
            if os.path.normcase(home) == k:
                del arrived[k]  # back exactly where it was: its index row never changed
            else:
                arrived[k] = home  # back in its folder under another name (its old one was taken)
        follow([(e.source, e.destination) for e in back.entries if e.action == "moved"])
        for d in reversed(created):
            try:
                Path(d).rmdir()  # only succeeds when empty again
            except OSError:
                pass

    stayed = {os.path.normcase(d) for d in arrived.values()}
    own_moves.forget(p for p in places if os.path.normcase(str(p)) not in stayed and not p.exists())
    logger.info("move timing: %d file(s): files %.2f s, index %.2f s", len(moves), time.perf_counter() - t_files - index_s, index_s)
    moved = arrived_count - rolled_back
    if moved:
        gp_store.record_move_action(
            gp_conn, 0, dest_folder=", ".join(sorted({m.dest for m in moves})), file_count=len(moves),
            dry_run=False, manifest_path=str(manifest_path), ok_count=moved, error_count=len(report.errors),
            label=label, library_id=moves[0].file.library_id,
            person_names=sorted({n for m in moves for n in m.file.names.values()}, key=str.casefold))
    return {
        "planned": len(moves), "moved": moved, "cancelled": cancelled, "rolled_back": rolled_back,
        "manifest_path": str(manifest_path) if moved else None,
        "errors": ([e.error for e in report.entries if e.action == "error"] + rollback_errors)[:5],
    }


# --- watched folders ------------------------------------------------------------------------

def auto_file_enabled(gp_conn: sqlite3.Connection, library_id: str) -> bool:
    return gp_conn.execute("SELECT 1 FROM auto_file_libraries WHERE library_id = ?", (library_id,)).fetchone() is not None


def set_auto_file(gp_conn: sqlite3.Connection, library_id: str, on: bool) -> None:
    inbox_writes.set_auto_file(gp_conn, library_id, on)
    gp_conn.commit()


def auto_file_moves(gp_conn: sqlite3.Connection, conn: sqlite3.Connection, library_id: str, root: Path,
                    paths: list[str]) -> list[Placement]:
    """What to file from a batch of new or changed paths in a watched folder. Only faces the sort
    attached with confidence carry a name here (pending ones don't), and group pictures without a
    rule wait for the user."""
    rels = []
    for p in paths:
        try:
            rels.append(Path(p).resolve().relative_to(root.resolve()).as_posix())
        except (OSError, ValueError):
            continue
    if not rels:
        return []
    ids = [r["id"] for r in file_rows_for(conn, rels)]
    primaries = primary_folders(gp_conn)
    moves, _ = classify(loose(_named_files(conn, library_id, root, ids), primaries, str(root)), primaries,
                        group_rules(gp_conn), settled=settled_groups(gp_conn))
    return already_there(moves)[0]


if __name__ == "__main__":
    root = Path("C:/lib")
    f = lambda i, *names: NamedFile("L", root, i, f"x/{i}.jpg", {name_key(n): n for n in names})
    prim = {"kestrel": "C:/lib/KESTREL", "willow": "C:/lib/WILLOW"}
    moves, qs = classify([f(1, "Kestrel"), f(2, "Kestrel", "Willow"), f(3, "Yucca"), f(4, "Willow", "Yucca")], prim, {})
    assert [(m.file.file_id, m.dest) for m in moves] == [(1, "C:/lib/KESTREL")]   # Yucca has no folder
    assert [q.file.file_id for q in qs] == [2, 4]                                 # group pictures ask
    assert qs[0].new_folder_parent == Path("C:/lib")
    moves, qs = classify([f(2, "Kestrel", "Willow")], prim, {group_key({"kestrel", "willow"}): GroupRule("C:/lib/OT2")})
    assert [(m.file.file_id, m.dest) for m in moves] == [(2, "C:/lib/OT2")] and not qs
    _, qs = classify([f(2, "Kestrel", "Willow")], prim, {group_key({"kestrel", "willow"}): GroupRule(None)})
    assert not qs                                                                # "leave it here" is remembered
    assert _under(f(9, "Kestrel"), "C:/lib/x") and _under(f(9, "Kestrel"), "c:/LIB/x/")
    assert not _under(f(9, "Kestrel"), "C:/lib/x2") and not _under(f(9, "Kestrel"), None)
    g = NamedFile("L", root, 2, "x/2.jpg", {"kestrel": "Kestrel", "willow": "Willow"}, 5, "h2")
    assert classify([g], prim, {}, settled={"h2"}) == ([], [])                  # already placed once

    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        src, dest = Path(tmp, "src"), Path(tmp, "KESTREL")
        (dest / "sub").mkdir(parents=True)
        src.mkdir()
        (src / "a.jpg").write_bytes(b"same")
        (src / "b.jpg").write_bytes(b"diff")
        (dest / "sub" / "a copy.jpg").write_bytes(b"same")
        (dest / "c.jpg").write_bytes(b"othr")                                     # same size, other bytes
        mk = lambda n: Placement(NamedFile("L", src, 1, n, {"kestrel": "Kestrel"}, 4, hash_file(src / n)), str(dest))
        keep, there = already_there([mk("a.jpg"), mk("b.jpg")])
        assert [m.file.path for m in there] == ["a.jpg"] and [m.file.path for m in keep] == ["b.jpg"]
    print("placement self-check ok")
