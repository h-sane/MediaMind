"""Cross-library person identity.

Per-library `index.db` files (`store/db.py`) are isolated, rebuildable
caches — deleting one just means the next scan starts cold. A person that
spans multiple libraries is not rebuildable that way: it is pure user
intent (a name, explicit links between local person clusters, and an
optional destination folder). That is exactly the class of state the app
already keeps outside any library, in the app data dir (see
`config.app_data_dir`, `core/libraries.py`'s `libraries.json`,
`core/discovery.py`) — so this store lives there too, in its own small
SQLite database, and never touches any per-library `index.db`.
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from mediamind.config import app_data_dir
from mediamind.store import db as store_db
from mediamind.store import unified_views
from mediamind.store.db import IndexConn, refuse_if_moved
from mediamind.store.new_database import make_new

_SCHEMA = """
CREATE TABLE IF NOT EXISTS global_persons (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    primary_location TEXT,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS global_person_links (
    global_person_id INTEGER NOT NULL REFERENCES global_persons(id) ON DELETE CASCADE,
    library_id TEXT NOT NULL,
    local_person_id INTEGER NOT NULL,
    provider_id TEXT NOT NULL,
    UNIQUE(library_id, local_person_id)
);
CREATE INDEX IF NOT EXISTS idx_global_links_person ON global_person_links(global_person_id);

CREATE TABLE IF NOT EXISTS dismissed_global_links (
    library_id_a TEXT NOT NULL,
    local_person_id_a INTEGER NOT NULL,
    library_id_b TEXT NOT NULL,
    local_person_id_b INTEGER NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (library_id_a, local_person_id_a, library_id_b, local_person_id_b)
);

CREATE TABLE IF NOT EXISTS dismissed_move_suggestions (
    global_person_id INTEGER NOT NULL REFERENCES global_persons(id) ON DELETE CASCADE,
    content_hash TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (global_person_id, content_hash)
);

CREATE TABLE IF NOT EXISTS global_move_actions (
    id TEXT PRIMARY KEY,
    global_person_id INTEGER NOT NULL,
    dest_folder TEXT NOT NULL,
    file_count INTEGER NOT NULL,
    dry_run INTEGER NOT NULL,
    manifest_path TEXT,
    started_at REAL NOT NULL,
    finished_at REAL,
    ok_count INTEGER,
    error_count INTEGER,
    undone INTEGER NOT NULL DEFAULT 0
);

-- Where a picture of exactly this set of people goes (core/placement.py). key: the sorted,
-- casefolded names joined by "|". dest NULL: leave such pictures where they are.
CREATE TABLE IF NOT EXISTS group_rules (
    key TEXT PRIMARY KEY,
    names TEXT NOT NULL,
    dest TEXT,
    created_at REAL NOT NULL
);

-- Folders a group keeps pictures of several of its people in (Scene/mixed, Group/all).
-- scope: the group's folder; it counts for people whose own folders are anywhere below it.
CREATE TABLE IF NOT EXISTS group_folders (
    scope TEXT NOT NULL,
    path TEXT NOT NULL,
    PRIMARY KEY (scope, path)
);

-- The folder picked for a set of people who are still asked about each time (not a rule).
CREATE TABLE IF NOT EXISTS group_picks (
    key TEXT PRIMARY KEY,
    dest TEXT NOT NULL
);

-- Group pictures the user already placed (or left where they are), by file content: never
-- asked about or moved again, whoever's folder is being filled later.
CREATE TABLE IF NOT EXISTS group_settled (
    content_hash TEXT PRIMARY KEY,
    created_at REAL NOT NULL
);

-- Watched folders whose new pictures are filed into people's folders by themselves.
CREATE TABLE IF NOT EXISTS auto_file_libraries (
    library_id TEXT PRIMARY KEY
);

-- Watched-folder arrivals (docs/WATCHDOG_PLAN.md D3-D5, §8). Paths here are absolute.
-- Every hashed file anywhere, so an arrival can be recognised as a copy of any of them (D3).
CREATE TABLE IF NOT EXISTS fingerprints (
    path TEXT PRIMARY KEY,
    library_id TEXT,
    content_hash TEXT NOT NULL,
    size INTEGER,
    phash TEXT,
    seen_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_fingerprints_hash ON fingerprints(content_hash);

-- Arrivals that already exist elsewhere. resolved: NULL (waiting), 'kept' or 'removed'.
CREATE TABLE IF NOT EXISTS arrival_copies (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    library_id TEXT NOT NULL,
    path TEXT NOT NULL,
    content_hash TEXT,
    size INTEGER,
    other_path TEXT NOT NULL,
    other_library_id TEXT,
    other_folder TEXT NOT NULL,
    at REAL NOT NULL,
    resolved TEXT
);

-- New files in a person's folder that show only other people (core/misplaced.py). Paths are
-- absolute. resolved: NULL (waiting), 'kept' (it belongs here), 'moved', 'gone'.
CREATE TABLE IF NOT EXISTS misplaced_arrivals (
    id INTEGER PRIMARY KEY,
    library_id TEXT NOT NULL,
    path TEXT NOT NULL,
    owner_key TEXT NOT NULL,
    owner_name TEXT NOT NULL,
    owner_folder TEXT NOT NULL,
    names TEXT NOT NULL,
    at REAL NOT NULL,
    resolved TEXT
);
CREATE INDEX IF NOT EXISTS idx_misplaced_path ON misplaced_arrivals(path);

-- Named examples of every library (D5), so an arrival batch never opens other libraries.
CREATE TABLE IF NOT EXISTS example_cache (
    library_id TEXT NOT NULL,
    provider_id TEXT NOT NULL,
    name_key TEXT NOT NULL,
    name TEXT NOT NULL,
    embedding BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_example_cache_lib ON example_cache(library_id);

-- Faces in arrivals nobody could name (D4). A group exists once similar faces span 3 files.
CREATE TABLE IF NOT EXISTS unknown_groups (
    id INTEGER PRIMARY KEY,
    created_at REAL NOT NULL,
    state TEXT              -- NULL: asking; 'named', 'dismissed', 'merged' (into another group), or 'dropped-from:<id>' (one face taken out of a group)
);
CREATE TABLE IF NOT EXISTS unknown_faces (
    library_id TEXT NOT NULL,
    face_id INTEGER NOT NULL,
    provider_id TEXT NOT NULL,
    file_key TEXT NOT NULL,  -- content hash: a video's frames and exact copies are one file
    embedding BLOB NOT NULL,
    group_id INTEGER,
    created_at REAL NOT NULL,
    PRIMARY KEY (library_id, face_id)
);

-- Two open unknown groups the user said are different people: never suggested together again.
CREATE TABLE IF NOT EXISTS unknown_groups_apart (
    a INTEGER NOT NULL,     -- the smaller group id
    b INTEGER NOT NULL,
    PRIMARY KEY (a, b)
);

-- Filed batches the user dismissed from Suggestions (global_move_actions rowid).
CREATE TABLE IF NOT EXISTS inbox_dismissed (
    move_id INTEGER PRIMARY KEY
);

-- Files whose automatic filing the user undid: never filed by themselves again.
CREATE TABLE IF NOT EXISTS filing_declined (
    content_hash TEXT PRIMARY KEY
);

-- Files the user confirmed may leave the folder they lie in for this person's own folder
-- elsewhere (core/placement.py waiting_confirm): a guest's pictures in a group folder move
-- out only once the user has looked at them. By file content and name key.
CREATE TABLE IF NOT EXISTS move_confirmed (
    content_hash TEXT NOT NULL,
    name_key TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (content_hash, name_key)
);

-- "Choose a home folder for X?" prompts the user turned down (by name key).
CREATE TABLE IF NOT EXISTS home_prompt_dismissed (
    name_key TEXT PRIMARY KEY,
    created_at REAL NOT NULL
);
"""


def global_people_db_path() -> Path:
    return app_data_dir() / "global_people.sqlite3"


_prepared: set[str] = set()


def prepare(conn: sqlite3.Connection) -> None:
    """Create the shared people tables, and bring an older store's up to date."""
    conn.executescript(_SCHEMA)
    # Migration for stores created before the undo feature: add the `undone`
    # column if this DB predates it (CREATE TABLE IF NOT EXISTS above won't
    # alter an existing table). ALTER is not idempotent, so guard it.
    for column in ("undone INTEGER NOT NULL DEFAULT 0", "label TEXT", "library_id TEXT", "person_names TEXT"):
        try:
            conn.execute(f"ALTER TABLE global_move_actions ADD COLUMN {column}")
        except sqlite3.OperationalError:
            pass  # column already exists
    conn.commit()


def open_global_db(db_path: Path | None = None) -> sqlite3.Connection:
    """The shared people store: its own file, or tables of the app-wide index."""
    if db_path is None and store_db.reads_unified():
        db_path = unified_views.build_index()  # MOVED is about the old files, not this one
    else:
        refuse_if_moved()
    path = db_path or global_people_db_path()
    make_new(path, prepare)
    ready = str(path) in _prepared
    conn = sqlite3.connect(path, timeout=30, factory=IndexConn)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout = {store_db.BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA foreign_keys = ON")
    if ready:
        return conn  # as db.open_db: setting up the schema needs the write lock
    # WAL, as the library databases: scans and the watcher write here while Suggestions and the
    # People view read, and with a rollback journal every reader held a writer's commit back.
    # Persistent once set; if another connection blocks the switch, the next open tries again.
    try:
        conn.execute("PRAGMA journal_mode = WAL")
    except sqlite3.OperationalError:
        pass
    prepare(conn)
    _prepared.add(str(path))
    return conn


@dataclass(frozen=True)
class GlobalPerson:
    id: int
    name: str
    primary_location: str | None


@dataclass(frozen=True)
class PersonLink:
    library_id: str
    local_person_id: int
    provider_id: str


# ---------------------------------------------------------------------------
# Global persons
# ---------------------------------------------------------------------------

def create_global_person(conn: sqlite3.Connection, name: str) -> int:
    person_id = _create(conn, name)
    conn.commit()
    return person_id


def _create(conn: sqlite3.Connection, name: str) -> int:
    return conn.execute("INSERT INTO main.global_persons (name, primary_location, created_at) VALUES (?, NULL, ?)",
                        (name, time.time())).lastrowid


def rename_global_person(conn: sqlite3.Connection, global_person_id: int, name: str) -> bool:
    cur = conn.execute(
        "UPDATE main.global_persons SET name = ? WHERE id = ?", (name, global_person_id)
    )
    conn.commit()
    return cur.rowcount > 0


def get_global_person(conn: sqlite3.Connection, global_person_id: int) -> GlobalPerson | None:
    row = conn.execute(
        "SELECT id, name, primary_location FROM global_persons WHERE id = ?",
        (global_person_id,),
    ).fetchone()
    if row is None:
        return None
    return GlobalPerson(id=row["id"], name=row["name"], primary_location=row["primary_location"])


def list_global_persons(conn: sqlite3.Connection) -> list[GlobalPerson]:
    rows = conn.execute(
        "SELECT id, name, primary_location FROM global_persons ORDER BY name COLLATE NOCASE"
    ).fetchall()
    return [GlobalPerson(id=r["id"], name=r["name"], primary_location=r["primary_location"]) for r in rows]


def set_primary_location(conn: sqlite3.Connection, global_person_id: int, path: str | None) -> bool:
    """Set (or clear, with path=None) a global person's primary physical
    location. This is an ABSOLUTE path, deliberately unlike
    `store.persons.set_primary_folder`'s library-relative one — it may point
    at a folder in a completely different library or an unregistered
    location. Setting it moves nothing by itself; it only marks a
    destination for future move suggestions (see `core/global_moves.py`,
    Phase 6/7)."""
    cur = conn.execute(
        "UPDATE main.global_persons SET primary_location = ? WHERE id = ?",
        (path, global_person_id),
    )
    conn.commit()
    return cur.rowcount > 0


def delete_global_person(conn: sqlite3.Connection, global_person_id: int) -> bool:
    cur = conn.execute("DELETE FROM main.global_persons WHERE id = ?", (global_person_id,))
    conn.commit()
    return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Links between a global identity and per-library local persons
# ---------------------------------------------------------------------------

def link(
    conn: sqlite3.Connection,
    global_person_id: int,
    library_id: str,
    local_person_id: int,
    provider_id: str,
) -> None:
    """Link a local (per-library) person to a global identity. Idempotent —
    re-linking the same (library_id, local_person_id) just repoints it, since
    that pair is unique per local person (one local person belongs to at
    most one global identity)."""
    _link(conn, global_person_id, library_id, local_person_id, provider_id)
    conn.commit()


def link_new(conn: sqlite3.Connection, people: list[tuple[int | str, str, int, str]]) -> None:
    """Link many people nobody linked yet, saved together: (global person, or the name to make one
    under, library_id, local_person_id, provider_id). In the one index the same number in two
    folders is one person, so the second joins the identity made for the first."""
    made: dict[int, int] = {}
    for who, library_id, local_person_id, provider_id in people:
        if isinstance(who, str):
            who = made.get(local_person_id) or _create(conn, who)
            if store_db.reads_unified():
                made[local_person_id] = who
        _link(conn, who, library_id, local_person_id, provider_id)
    if people:
        conn.commit()


def _link(conn: sqlite3.Connection, global_person_id: int, library_id: str, local_person_id: int, provider_id: str) -> None:
    conn.execute(
        "DELETE FROM main.global_person_links WHERE library_id = ? AND local_person_id = ?",
        (library_id, local_person_id),
    )
    conn.execute(
        "INSERT INTO main.global_person_links (global_person_id, library_id, local_person_id, provider_id) "
        "VALUES (?, ?, ?, ?)",
        (global_person_id, library_id, local_person_id, provider_id),
    )


def unlink(conn: sqlite3.Connection, library_id: str, local_person_id: int) -> bool:
    cur = conn.execute(
        "DELETE FROM main.global_person_links WHERE library_id = ? AND local_person_id = ?",
        (library_id, local_person_id),
    )
    conn.commit()
    return cur.rowcount > 0


def links_for_global(conn: sqlite3.Connection, global_person_id: int) -> list[PersonLink]:
    rows = conn.execute(
        "SELECT library_id, local_person_id, provider_id FROM global_person_links WHERE global_person_id = ?",
        (global_person_id,),
    ).fetchall()
    return [PersonLink(r["library_id"], r["local_person_id"], r["provider_id"]) for r in rows]


def links_by_global(conn: sqlite3.Connection) -> dict[int, list[PersonLink]]:
    """`links_for_global` for everyone, in one read."""
    out: dict[int, list[PersonLink]] = {}
    for global_person_id, link in all_links(conn):
        out.setdefault(global_person_id, []).append(link)
    return out


def global_for_local(conn: sqlite3.Connection, library_id: str, local_person_id: int) -> int | None:
    row = conn.execute(
        "SELECT global_person_id FROM global_person_links WHERE library_id = ? AND local_person_id = ?",
        (library_id, local_person_id),
    ).fetchone()
    return row["global_person_id"] if row else None


def all_links(conn: sqlite3.Connection) -> list[tuple[int, PersonLink]]:
    """Every (global_person_id, link) pair — used by the aggregation read to
    group local persons by global identity in one query instead of N."""
    rows = conn.execute(
        "SELECT global_person_id, library_id, local_person_id, provider_id FROM global_person_links"
    ).fetchall()
    return [(r["global_person_id"], PersonLink(r["library_id"], r["local_person_id"], r["provider_id"])) for r in rows]


# ---------------------------------------------------------------------------
# Dismissed cross-library link suggestions ("not the same person")
# ---------------------------------------------------------------------------

def dismiss_link_suggestion(
    conn: sqlite3.Connection,
    library_id_a: str,
    local_person_id_a: int,
    library_id_b: str,
    local_person_id_b: int,
) -> None:
    """Normalized so lookup doesn't care which side of the pair the caller
    passes first — same reasoning as `store.persons.dismiss_merge_suggestion`."""
    a = (library_id_a, local_person_id_a)
    b = (library_id_b, local_person_id_b)
    if b < a:
        a, b = b, a
    conn.execute(
        "INSERT OR IGNORE INTO main.dismissed_global_links "
        "(library_id_a, local_person_id_a, library_id_b, local_person_id_b, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (a[0], a[1], b[0], b[1], time.time()),
    )
    conn.commit()


def dismissed_link_pairs(conn: sqlite3.Connection) -> set[tuple[str, int, str, int]]:
    rows = conn.execute(
        "SELECT library_id_a, local_person_id_a, library_id_b, local_person_id_b FROM dismissed_global_links"
    ).fetchall()
    return {(r["library_id_a"], r["local_person_id_a"], r["library_id_b"], r["local_person_id_b"]) for r in rows}


# ---------------------------------------------------------------------------
# Dismissed physical-move suggestions
# ---------------------------------------------------------------------------

def dismiss_move_suggestion(conn: sqlite3.Connection, global_person_id: int, content_hash: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO main.dismissed_move_suggestions (global_person_id, content_hash, created_at) "
        "VALUES (?, ?, ?)",
        (global_person_id, content_hash, time.time()),
    )
    conn.commit()


def dismissed_move_hashes(conn: sqlite3.Connection, global_person_id: int) -> set[str]:
    rows = conn.execute(
        "SELECT content_hash FROM dismissed_move_suggestions WHERE global_person_id = ?",
        (global_person_id,),
    ).fetchall()
    return {r["content_hash"] for r in rows}


# ---------------------------------------------------------------------------
# Move-action audit trail (cross-library moves have no single library's
# `organize_actions` table to belong to)
# ---------------------------------------------------------------------------

def record_move_action(
    conn: sqlite3.Connection,
    global_person_id: int,
    dest_folder: str,
    file_count: int,
    dry_run: bool,
    manifest_path: str,
    ok_count: int,
    error_count: int,
    *,
    label: str | None = None,
    library_id: str | None = None,
    person_names: list[str] | None = None,
) -> str:
    action_id = uuid.uuid4().hex[:12]
    now = time.time()
    conn.execute(
        "INSERT INTO main.global_move_actions "
        "(id, global_person_id, dest_folder, file_count, dry_run, manifest_path, "
        " started_at, finished_at, ok_count, error_count, label, library_id, person_names) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (action_id, global_person_id, dest_folder, file_count, int(dry_run), manifest_path,
         now, now, ok_count, error_count, label, library_id,
         json.dumps(person_names) if person_names is not None else None),
    )
    conn.commit()
    return action_id


@dataclass(frozen=True)
class UndoableMove:
    """The most recent reversible move batch, identified by its manifest.

    A single `execute_move_plan` call writes ONE manifest but records one
    `global_move_actions` row per person in the batch, all sharing that
    `manifest_path`. Undo therefore operates on the whole manifest (all its
    rows), not a single person's row — otherwise "undo the last move" would
    only reverse part of what the user saw as one action."""
    manifest_path: str
    file_count: int
    dest_folders: list[str]
    started_at: float


def latest_undoable_move(conn: sqlite3.Connection, manifest_path: str | None = None) -> UndoableMove | None:
    """The most recent non-dry-run, not-yet-undone move batch (or that batch of
    `manifest_path`). Returns None when there is nothing to undo (so the UI can
    hide the affordance)."""
    row = conn.execute(
        "SELECT manifest_path, MAX(started_at) AS ts, SUM(file_count) AS files "
        "FROM global_move_actions "
        "WHERE dry_run = 0 AND undone = 0 AND manifest_path IS NOT NULL AND (? IS NULL OR manifest_path = ?) "
        "GROUP BY manifest_path ORDER BY ts DESC LIMIT 1",
        (manifest_path, manifest_path),
    ).fetchone()
    if row is None:
        return None
    dests = conn.execute(
        "SELECT DISTINCT dest_folder FROM global_move_actions WHERE manifest_path = ?",
        (row["manifest_path"],),
    ).fetchall()
    return UndoableMove(
        manifest_path=row["manifest_path"],
        file_count=int(row["files"] or 0),
        dest_folders=[d["dest_folder"] for d in dests if d["dest_folder"]],
        started_at=float(row["ts"]),
    )


def mark_manifest_undone(conn: sqlite3.Connection, manifest_path: str) -> int:
    """Mark every action row for a manifest undone so it can't be undone
    twice; returns how many rows were flipped."""
    cur = conn.execute(
        "UPDATE main.global_move_actions SET undone = 1 WHERE manifest_path = ? AND undone = 0",
        (manifest_path,),
    )
    conn.commit()
    return cur.rowcount
