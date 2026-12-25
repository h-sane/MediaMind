"""Every folder's people in one pass over the app-wide index, for pages that cover all folders.

The same answer as asking each folder's connection in turn, which costs three opens per folder and
a set of views each time: 16 seconds for the People view on a large library."""

from __future__ import annotations

import heapq
import json
import logging
import sqlite3
from contextlib import closing

import numpy as np

from mediamind.store.db import LibraryOffline, open_library_db
from mediamind.store.unified_views import build_index, open_index

SAMPLES = 4
logger = logging.getLogger(__name__)


def _adopt(libraries: list) -> None:
    """A folder the index does not know by this id yet (just added) is opened once, which gives it
    the records of the place it is at."""
    with closing(open_index()) as conn:
        known = {r["id"] for r in conn.execute("SELECT id FROM folders")}
    for library in libraries:
        if library.id not in known:
            try:
                open_library_db(library.root).close()
            except (LibraryOffline, OSError, sqlite3.Error):
                logger.info("people of a folder left out: it cannot be opened")


def folder_people(libraries: list) -> dict[str, tuple[str, list[dict]]]:
    """library_id -> (face provider, its people) for every folder that has had a face scan. A person
    is {id, auto_label, name, primary_folder_path, faces, media, samples}."""
    _adopt(libraries)
    wanted = {library.id for library in libraries}
    with closing(open_index()) as conn:
        providers: dict[str, str] = {}
        for r in conn.execute("SELECT folder_id, params FROM scans WHERE type = 'faces' ORDER BY finished_at DESC"):
            if r["folder_id"] in wanted:
                providers.setdefault(r["folder_id"], json.loads(r["params"] or "{}").get("provider_id", ""))
        counts, samples = _faces_per_folder(conn, providers)
        people = {r["id"]: r for r in conn.execute("SELECT id, provider_id, auto_label, name FROM persons")}
        kept = {(r["folder_id"], r["person_id"]): r["primary_folder_path"]
                for r in conn.execute("SELECT folder_id, person_id, primary_folder_path FROM person_folders")}

    out: dict[str, tuple[str, list[dict]]] = {lib: (provider, []) for lib, provider in providers.items()}
    # A folder's people: those it keeps a record of, and those with a face in it.
    for lib, person_id in sorted(set(counts) | {k for k in kept if k[0] in providers}, key=lambda k: (k[0], k[1])):
        person = people.get(person_id)
        if person is None or person["provider_id"] != providers[lib]:
            continue
        faces, media = counts.get((lib, person_id), (0, 0))
        out[lib][1].append({"id": person_id, "auto_label": person["auto_label"], "name": person["name"],
                            "primary_folder_path": kept.get((lib, person_id)), "faces": faces, "media": media,
                            "samples": samples.get((lib, person_id), [])})
    return out


def _faces_per_folder(conn: sqlite3.Connection, providers: dict[str, str]):
    """({(folder, person): (faces, files)}, {(folder, person): its SAMPLES biggest faces}).

    Counted per directory first, then added up into every registered folder above it: folders lie
    inside each other, and joining each of them to all its faces took seconds."""
    holding = folders_holding(conn)
    holders: dict[tuple[int, str], list[str]] = {}  # directory -> the scanned folders holding it
    place: dict[int, tuple[int, str]] = {}
    plain = conn.cursor()
    plain.row_factory = None  # and read at once: a row object per face took longer than the read
    for file_id, volume_id, path_key in plain.execute(
            "SELECT id, volume_id, path_key FROM files WHERE id IN (SELECT file_id FROM faces)").fetchall():
        at = place[file_id] = (volume_id, path_key.rpartition("/")[0])
        if at not in holders:
            holders[at] = [lib for lib in holding(volume_id, path_key) if lib in providers]
    here: dict[tuple, list] = {}  # (directory, provider, person) -> [faces, files, [(-area, face id)]]
    for face_id, provider, person_id, file_id, area in plain.execute(
            "SELECT id, provider_id, person_id, file_id, (bbox_x2 - bbox_x1) * (bbox_y2 - bbox_y1)"
            " FROM faces WHERE person_id IS NOT NULL").fetchall():
        at = place.get(file_id)
        if at is None or not holders[at]:
            continue
        found = here.setdefault((at, provider, person_id), [0, set(), []])
        found[0] += 1
        found[1].add(file_id)
        found[2].append((-area, face_id))
    counts: dict[tuple[str, int], tuple[int, int]] = {}
    biggest: dict[tuple[str, int], list] = {}
    for (at, provider, person_id), (faces, files, sizes) in here.items():
        top = heapq.nsmallest(SAMPLES, sizes)
        for lib in holders[at]:
            if providers[lib] != provider:
                continue
            key = (lib, person_id)
            had = counts.get(key, (0, 0))
            counts[key] = (had[0] + faces, had[1] + len(files))
            biggest.setdefault(key, []).extend(top)
    return counts, {key: [face_id for _, face_id in heapq.nsmallest(SAMPLES, sizes)] for key, sizes in biggest.items()}


def app_wide() -> sqlite3.Connection:
    """The whole index, made first if nothing has opened it yet, with every registered folder
    known by its current id: one added again since it was last opened still has its records
    under the old one, and a query over all folders would leave them out."""
    from mediamind.core.libraries import LibraryRegistry  # imports modules that import the doors

    build_index()
    _adopt(LibraryRegistry().list())
    return open_index()


def folders_holding(conn: sqlite3.Connection):
    """A function (volume_id, path_key) -> ids of the folders that hold the file at that place."""
    at: dict[tuple[int, str], list[str]] = {}
    for f in conn.execute("SELECT id, volume_id, path FROM folders"):
        at.setdefault((f["volume_id"], f["path"].casefold()), []).append(f["id"])

    def holding(volume_id: int, path_key: str) -> list[str]:
        parts = path_key.split("/")[:-1]
        return [lib for i in range(len(parts) + 1) for lib in at.get((volume_id, "/".join(parts[:i])), ())]

    return holding


def folders_waiting(arrived_since: float) -> set[str]:
    """Folders holding a duplicate flag or an unanswered question about an arrival. Suggestions
    opens no others."""
    with closing(app_wide()) as conn:
        return {r[0] for r in conn.execute(
            """SELECT folder_id FROM duplicate_flags WHERE dismissed = 0
               UNION
               SELECT folder_id FROM pending_matches WHERE decision IS NULL
                 AND folder_id IN (SELECT folder_id FROM watch_arrivals WHERE arrived_at > ?)""",
            (arrived_since,))}


def latest_face_scans(libraries: list) -> dict[str, tuple[str, float | None]]:
    """folder id -> (id, finished_at) of its latest face scan, as each folder's own view answers it."""
    _adopt(libraries)
    wanted = {library.id for library in libraries}
    out: dict[str, tuple[str, float | None]] = {}
    with closing(open_index()) as conn:
        for r in conn.execute("SELECT id, folder_id, finished_at FROM scans WHERE type = 'faces'"
                              " ORDER BY finished_at DESC"):
            if r["folder_id"] in wanted:
                out.setdefault(r["folder_id"], (r["id"], r["finished_at"]))
    return out


def folders_with_arrivals(arrived_since: float) -> set[str]:
    """Folders that took in a file since `arrived_since`: the only ones that can have a question
    about a recent arrival, so the others need not be opened to find out."""
    with closing(app_wide()) as conn:
        return {r[0] for r in conn.execute(
            "SELECT DISTINCT folder_id FROM watch_arrivals WHERE arrived_at > ?", (arrived_since,))}


def folders_with_nobody_named(libraries: list) -> set[str]:
    """Of these folders, those the index knows that hold no file with a named person in it: Move
    can take nothing from them, so they need not be opened to count what is ready. A folder the
    index does not know by its id is never in the answer."""
    _adopt(libraries)
    wanted = {library.id for library in libraries}
    out: set[str] = set()
    with closing(open_index()) as conn:
        for r in conn.execute("SELECT id, volume_id, path FROM folders").fetchall():
            if r["id"] not in wanted:
                continue
            # The same range the folder's own view reads; "0" follows "/".
            prefix = f"{r['path'].casefold()}/" if r["path"] else ""
            if not conn.execute(
                    """SELECT 1 FROM files fi JOIN faces f ON f.file_id = fi.id JOIN persons p ON p.id = f.person_id
                       WHERE fi.volume_id = ? AND fi.path_key >= ? AND fi.path_key < ? AND p.name IS NOT NULL
                       LIMIT 1""",
                    (r["volume_id"], prefix, prefix[:-1] + "0" if prefix else "\U0010ffff")).fetchone():
                out.add(r["id"])
    return out


def persons_by_folder(wanted: str, key_of) -> list[tuple[str, int]]:
    """(folder id, person id) for every folder that has a person whose name has the key `wanted`:
    one it keeps a record of, or has a face of."""
    with closing(app_wide()) as conn:
        ids = [r["id"] for r in conn.execute("SELECT id, name FROM persons WHERE name IS NOT NULL")
               if key_of(r["name"]) == wanted]
        marks = ",".join("?" * len(ids))
        found = {(r["folder_id"], r["person_id"]) for r in conn.execute(
            f"SELECT folder_id, person_id FROM person_folders WHERE person_id IN ({marks})", ids)}
        holding = folders_holding(conn)
        for r in conn.execute(
                "SELECT DISTINCT f.person_id, fi.volume_id, fi.path_key FROM faces f JOIN files fi"
                f" ON fi.id = f.file_id WHERE f.person_id IN ({marks})", ids):
            found.update((lib, r["person_id"]) for lib in holding(r["volume_id"], r["path_key"]))
        return sorted(found)


def centroids() -> dict[int, np.ndarray]:
    with closing(open_index()) as conn:
        return {r["id"]: np.frombuffer(r["centroid"], dtype=np.float32)
                for r in conn.execute("SELECT id, centroid FROM persons WHERE centroid IS NOT NULL")}
