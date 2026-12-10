"""Every folder's people in one pass over the app-wide index, for pages that cover all folders.

The same answer as asking each folder's connection in turn, which costs three opens per folder and
a set of views each time: 16 seconds for the People view on a large library."""

from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import closing

import numpy as np

from mediamind.store.db import LibraryOffline, open_library_db
from mediamind.store.unified_views import open_index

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
        conn.execute("CREATE TEMP TABLE wanted (folder_id TEXT PRIMARY KEY, volume_id INTEGER, lo TEXT, hi TEXT, "
                     "provider_id TEXT)")
        for r in conn.execute("SELECT id, volume_id, path FROM folders").fetchall():
            if r["id"] in providers:
                # The same range the folder's own view reads; "0" follows "/".
                prefix = f"{r['path'].casefold()}/" if r["path"] else ""
                conn.execute("INSERT INTO temp.wanted VALUES (?, ?, ?, ?, ?)",
                             (r["id"], r["volume_id"], prefix, prefix[:-1] + "0" if prefix else "\U0010ffff",
                              providers[r["id"]]))
        # CROSS JOIN: start from the folders, so each is one range of the files index.
        conn.execute("""CREATE TEMP TABLE seen AS
            SELECT w.folder_id, f.person_id, f.id, f.file_id,
                   (f.bbox_x2 - f.bbox_x1) * (f.bbox_y2 - f.bbox_y1) AS area
            FROM temp.wanted w
            CROSS JOIN files fi ON fi.volume_id = w.volume_id AND fi.path_key >= w.lo AND fi.path_key < w.hi
            CROSS JOIN faces f ON f.file_id = fi.id
            WHERE f.provider_id = w.provider_id AND f.person_id IS NOT NULL""")
        counts = {(r["folder_id"], r["person_id"]): (r["faces"], r["media"]) for r in conn.execute(
            "SELECT folder_id, person_id, COUNT(*) AS faces, COUNT(DISTINCT file_id) AS media "
            "FROM temp.seen GROUP BY folder_id, person_id")}
        samples: dict[tuple[str, int], list[int]] = {}
        for r in conn.execute(f"""SELECT folder_id, person_id, id FROM (
                SELECT folder_id, person_id, id, ROW_NUMBER() OVER (
                    PARTITION BY folder_id, person_id ORDER BY area DESC, id) AS n FROM temp.seen)
                WHERE n <= {SAMPLES} ORDER BY folder_id, person_id, n"""):
            samples.setdefault((r["folder_id"], r["person_id"]), []).append(r["id"])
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


def centroids() -> dict[int, np.ndarray]:
    with closing(open_index()) as conn:
        return {r["id"]: np.frombuffer(r["centroid"], dtype=np.float32)
                for r in conn.execute("SELECT id, centroid FROM persons WHERE centroid IS NOT NULL")}
