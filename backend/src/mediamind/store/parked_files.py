"""What the index knew about the files of ignored folders, kept aside (core/ignored_folders.py).

Their rows leave the index, so every page and count is right without a word about ignoring; their
faces and questions go with them. The rows themselves wait here, with the user's own labels, and
come back when the folder does: the files are then not read again. Found faces, names and Nos are
keyed by content and never leave the index.

A database of its own: nothing here is needed to read the index.
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from mediamind.config import app_data_dir
from mediamind.store import scoped
from mediamind.store.persons import upsert_file

_FACTS = ("kind", "size", "mtime", "content_hash", "decoded_ok", "phash", "full_hash", "width", "height")
# Lists kept by path: (table, the column naming the file). Worked out again by the next scan.
_BY_PATH = (("duplicate_members", "path"), ("duplicate_flags", "path"), ("duplicate_flags", "match_path"),
            ("watch_arrivals", "path"), ("unprocessed_files", "path"))


def _db_path() -> Path:
    return app_data_dir() / "parked_files.sqlite3"


def _open() -> sqlite3.Connection:
    conn = sqlite3.connect(_db_path(), timeout=30)
    conn.row_factory = sqlite3.Row
    # `home`: the folder index a row came from, "" for the one index.
    conn.execute("CREATE TABLE IF NOT EXISTS parked (home TEXT NOT NULL, path_key TEXT NOT NULL, path TEXT NOT NULL,"
                 " content_hash TEXT, facts TEXT NOT NULL, PRIMARY KEY (home, path_key))")
    return conn


def _home(conn: sqlite3.Connection, library_id: str) -> str:
    return "" if scoped.folder_of(conn) else library_id


def _inside(rel: str, prefix: str) -> bool:
    return not prefix or rel.casefold().startswith(prefix)


def park(conn: sqlite3.Connection, root: Path, library_id: str, folder: str) -> int:
    """Take the files under `folder` (relative to `root`, "" for all of it) out of this folder's
    index. Returns how many. Kept here before they leave there, so a stop in between loses nothing."""
    prefix = folder.strip("/").casefold() + "/" if folder.strip("/") else ""
    rows = [dict(r) for r in conn.execute(f"SELECT id, path, {', '.join(_FACTS)} FROM files") if _inside(r["path"], prefix)]
    labels: dict[str, dict] = {}
    for r in conn.execute("SELECT path, person_id, tagged_at FROM manual_tags"):
        if _inside(r["path"], prefix):
            labels.setdefault(r["path"], {}).setdefault("tags", []).append([r["person_id"], r["tagged_at"]])
    for r in conn.execute("SELECT path, kept_at FROM no_face_kept"):
        if _inside(r["path"], prefix):
            labels.setdefault(r["path"], {})["kept_at"] = r["kept_at"]

    home = _home(conn, library_id)
    known = {r["path"]: r for r in rows}
    keep = []
    for rel in {*known, *labels}:
        full = str(root / rel)
        row = known.get(rel)
        facts = labels.get(rel, {}) | ({"file": {c: row[c] for c in _FACTS}} if row else {})
        keep.append((home, os.path.normcase(full), full, row["content_hash"] if row else None, json.dumps(facts)))
    if keep:
        with closing(_open()) as aside:
            aside.executemany("INSERT OR REPLACE INTO parked VALUES (?, ?, ?, ?, ?)", keep)
            aside.commit()

    where, args = scoped.here(conn)
    for table, column in _BY_PATH:
        gone = {r[0] for r in conn.execute(f"SELECT {column} FROM {table}") if _inside(r[0], prefix)}
        conn.executemany(f"DELETE FROM main.{table} WHERE {column} = ?{where}", [(p, *args) for p in gone])
    for rel in labels:
        row = scoped.place(conn, rel)
        at = {"volume_id": row["volume_id"], "path_key": row["path_key"]} if "path_key" in row else row
        for table in ("manual_tags", "no_face_kept"):
            conn.execute(f"DELETE FROM main.{table} WHERE {' AND '.join(f'{c} = ?' for c in at)}", tuple(at.values()))
    conn.executemany("DELETE FROM main.files WHERE id = ?", [(r["id"],) for r in rows])
    conn.commit()
    return len(rows)


def unpark(conn: sqlite3.Connection, root: Path, library_id: str, still_ignored) -> int:
    """Put back every row kept for a place below `root` that `still_ignored(path)` no longer holds.
    A record made since (the file was scanned again) stands. Returns how many files came back."""
    if not _db_path().exists():
        return 0
    base = str(root).rstrip("\\/")
    lo = os.path.normcase(base) + os.sep
    # The one index takes back rows of any home: they may date from before the switch.
    homes = None if scoped.folder_of(conn) else ("", library_id)
    with closing(_open()) as aside:
        rows = [r for r in aside.execute("SELECT * FROM parked WHERE path_key >= ? AND path_key < ?",
                                         (lo, lo[:-1] + chr(ord(os.sep) + 1)))
                if (homes is None or r["home"] in homes) and not still_ignored(r["path"])]
        people = {r["id"] for r in conn.execute("SELECT id FROM persons")}
        have = {r["path"].casefold() for r in conn.execute("SELECT path FROM files")}
        back = 0
        for r in rows:
            facts = json.loads(r["facts"])
            rel = r["path"][len(base) + 1:].replace("\\", "/")
            if (f := facts.get("file")) and rel.casefold() not in have:
                upsert_file(conn, rel, f["kind"], f["size"], f["mtime"], f["content_hash"], f["decoded_ok"],
                            phash=f["phash"], full_hash=f["full_hash"], width=f["width"], height=f["height"])
                back += 1
            place = scoped.place(conn, rel)
            for person_id, tagged_at in facts.get("tags", []):
                if person_id in people:
                    _insert(conn, "manual_tags", place | {"person_id": person_id, "tagged_at": tagged_at})
            if "kept_at" in facts:
                _insert(conn, "no_face_kept", place | {"kept_at": facts["kept_at"]})
        conn.commit()
        # A row of the one index is every folder's; one of a folder index is only that folder's.
        aside.executemany("DELETE FROM parked WHERE home = ? AND path_key = ?",
                          [(r["home"], r["path_key"]) for r in rows if homes is None or r["home"] == library_id])
        aside.commit()
    return back


def _insert(conn: sqlite3.Connection, table: str, row: dict) -> None:
    conn.execute(f"INSERT OR IGNORE INTO main.{table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                 tuple(row.values()))


def hashes() -> set[str]:
    """Content of every file kept here: a name with a face in one of them is still someone's."""
    if not _db_path().exists():
        return set()
    with closing(_open()) as aside:
        return {r[0] for r in aside.execute("SELECT DISTINCT content_hash FROM parked WHERE content_hash IS NOT NULL")}


def tagged() -> set[int]:
    """People the user labelled one of these files with."""
    if not _db_path().exists():
        return set()
    with closing(_open()) as aside:
        return {t[0] for r in aside.execute("SELECT facts FROM parked WHERE facts LIKE '%\"tags\"%'")
                for t in json.loads(r[0]).get("tags", [])}


def forget_shared(gp: sqlite3.Connection, folder: str) -> None:
    """The app-wide lists: fingerprints of files under `folder` (absolute), and open copy pairs with
    a side there. Pairs the user answered stay answered."""
    lo = os.path.normcase(folder).rstrip("\\/") + os.sep

    def there(path: str) -> bool:
        return os.path.normcase(path).startswith(lo)

    gp.executemany("DELETE FROM main.fingerprints WHERE path = ?",
                   [(r["path"],) for r in gp.execute("SELECT path FROM fingerprints").fetchall() if there(r["path"])])
    gp.executemany("DELETE FROM main.arrival_copies WHERE id = ?",
                   [(r["id"],) for r in gp.execute("SELECT id, path, other_path FROM arrival_copies WHERE resolved IS NULL").fetchall()
                    if there(r["path"]) or there(r["other_path"])])
    gp.commit()
