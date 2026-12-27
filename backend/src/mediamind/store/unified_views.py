"""One folder's view of the app-wide index (docs/ONE_INDEX_BLUEPRINT.md, stage 3).

The connection opens `index.sqlite3` and creates TEMP views named like a folder index's tables, so
the SQL written for folder indexes reads unchanged, and a write can scope itself with a subquery on
the view. Writes name `main.<table>`; unqualified names are the views.

`old` is an empty folder index: the source of each view's column order, and of `meta`.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import closing
from pathlib import Path

from mediamind.config import app_data_dir, library_index_db_path
from mediamind.core.reachability import is_root_reachable
from mediamind.core.volumes import locate
from mediamind.store.unified_schema import SCHEMA

BY_CONTENT = ("face_assignments", "rejected_matches", "rejected_person_files")
NARROWED = ("files", "faces", "persons", "rejected_face_regions", "manual_tags", "no_face_kept",
            "dismissed_merge_suggestions", *BY_CONTENT)
# Tables that carry a folder_id.
OF_A_FOLDER = ("embeddings", "scans", "duplicate_groups", "duplicate_members", "dedupe_dismissals",
               "duplicate_flags", "organize_actions", "manifest_entries", "unprocessed_files",
               "watch_arrivals", "video_signatures", "pending_matches", "route_choices",
               "folder_bindings", "folder_binding_members", "binding_suggestions")
FROM_TEMPLATE = ("meta",)
# One list for every folder: an ignored file is ignored wherever it turns up (keyed by content).
SHARED = ("ignored_files",)


def _quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


_registered: tuple | None = None  # (libraries.json and its file time, index key -> Library), read again when it changes


def _library(root: Path):
    from mediamind.core.libraries import REGISTRY_FILENAME, Library, LibraryRegistry  # imports modules that import the doors

    global _registered
    wanted = library_index_db_path(root)
    listed = app_data_dir() / REGISTRY_FILENAME
    try:
        at = (str(listed), listed.stat().st_mtime_ns)
    except OSError:
        at = None
    known = _registered
    if at is None or known is None or known[0] != at:
        by_key: dict[str, Library] = {}
        for library in LibraryRegistry().list():
            by_key.setdefault(library_index_db_path(library.root).parent.name, library)
        known = _registered = (at, by_key)
    library = known[1].get(wanted.parent.name)
    if library is not None:
        return library
    # Not registered: its own entry, keyed like its folder index was, as opening one always created it.
    return Library(id=f"path:{wanted.parent.name}", path=str(root), name=root.name)


def _template() -> Path:
    from mediamind.store.db import _prepared, open_db  # db imports this module

    empty = app_data_dir() / "library_index" / "empty.db"
    # Not just `exists()`: another thread's half-built file has no tables to take columns from yet.
    if str(empty) not in _prepared or not empty.exists():
        open_db(empty, template=True).close()
    return empty


_building = threading.Lock()


class IndexMissing(RuntimeError):
    def __init__(self, index: Path) -> None:
        super().__init__(f"MediaMind's index is missing ({index.name} in its app data folder). Put it back, "
                         "or run `mediamind index rollback` to return to the folder indexes.")


def moved_marker() -> Path:
    from mediamind.store.db import moved_marker as marker  # db imports this module

    return marker()


def build_index() -> Path:
    """The app-wide index, created if it is not there. Built aside and renamed into place, so
    no other thread or process ever opens it half-built."""
    index = app_data_dir() / "index.sqlite3"
    with _building:
        if index.exists():
            return index
        if moved_marker().exists():
            # An empty one here would look like every name and face had gone.
            raise IndexMissing(index)
        index.parent.mkdir(parents=True, exist_ok=True)
        aside = index.with_name(f"index.new-{os.getpid()}.sqlite3")
        aside.unlink(missing_ok=True)
        with closing(sqlite3.connect(aside)) as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(SCHEMA)
            conn.commit()
        try:
            os.link(aside, index)  # unlike rename, never replaces one on any system
        except FileExistsError:  # another process got there first
            pass
        aside.unlink()
    return index


def open_index() -> sqlite3.Connection:
    """The whole index, no folder's view: for what is the same in every folder (settle, export)."""
    index = app_data_dir() / "index.sqlite3"
    if not index.exists():
        raise FileNotFoundError(f"there is no {index.name} yet")
    conn = sqlite3.connect(index)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 10000")
        _bring_up_to_date(conn, index)
    except BaseException:
        conn.close()
        raise
    return conn


_version_lock = threading.Lock()
_version_conn: tuple[Path, sqlite3.Connection] | None = None


def index_version() -> int:
    """PRAGMA data_version of the index, read on one connection kept for it: the number changes
    whenever another connection commits (a scan, a move, another program), so a cheap O(1) check
    tells a cache it is stale. -1 while there is no index."""
    with _version_lock:
        conn = _kept()
        return -1 if conn is None else conn.execute("PRAGMA data_version").fetchone()[0]


def _kept() -> sqlite3.Connection | None:
    """The kept connection (`index_version`'s); call with _version_lock held."""
    global _version_conn
    index = app_data_dir() / "index.sqlite3"
    if not index.exists():
        return None
    if _version_conn is None or _version_conn[0] != index:
        if _version_conn is not None:
            _version_conn[1].close()
        _version_conn = (index, sqlite3.connect(index, check_same_thread=False))
    return _version_conn[1]


def face_in_folder(folder_id: str, face_id: int) -> tuple | None:
    """(file id, path inside the folder, kind, frame, bbox, person, confidence, [bbox of each face
    of that frame], content hash) of one face of the folder `folder_id`, read on the kept connection: a face
    picture asks this, a dozen at once for one question's bubbles, and a folder's own connection
    (its views made afresh) costs more than the picture. None when the folder or the face is not
    in the index, or the face's file is not inside the folder (as its view would say)."""
    with _version_lock:
        conn = _kept()
        if conn is None:
            return None
        folder = conn.execute("SELECT volume_id, path FROM folders WHERE id = ?", (folder_id,)).fetchone()
        if folder is None:
            return None
        row = conn.execute(
            """SELECT f.file_id, fi.volume_id, fi.path, fi.path_key, fi.kind, f.frame_no,
                      f.bbox_x1, f.bbox_y1, f.bbox_x2, f.bbox_y2, f.person_id, f.confidence, fi.content_hash
               FROM faces f JOIN files fi ON fi.id = f.file_id WHERE f.id = ?""", (face_id,)).fetchone()
        if row is None:
            return None
        volume, base = folder
        prefix = f"{base.casefold()}/" if base else ""
        if row[1] != volume or (prefix and not (prefix <= row[3] < prefix[:-1] + "0")):
            return None
        boxes = conn.execute("SELECT bbox_x1, bbox_y1, bbox_x2, bbox_y2 FROM faces WHERE file_id = ? AND frame_no = ?",
                             (row[0], row[5])).fetchall()
    rel = row[2][len(base) + 1:] if base else row[2]
    return (row[0], rel, row[4], row[5], tuple(row[6:10]), row[10], row[11], [tuple(b) for b in boxes], row[12])


def _add_folder(conn: sqlite3.Connection, library) -> sqlite3.Row:
    """A folder id the index does not know. The only time this door asks the drive.

    A folder keeps its records by where it is, as its own index file did: one that was removed and
    added again, or opened before it was registered, hands them to its new id."""
    from mediamind.store.db import LibraryOffline  # db imports this module

    if not is_root_reachable(library.root):
        raise LibraryOffline(library.root)
    key, root, inside = locate(library.root)
    conn.execute("INSERT OR IGNORE INTO volumes (key, root) VALUES (?, ?)", (key, root))
    volume_id = conn.execute("SELECT id FROM volumes WHERE key = ?", (key,)).fetchone()["id"]
    before = next((r["id"] for r in conn.execute("SELECT id, path FROM folders WHERE volume_id = ?", (volume_id,))
                   if r["path"].casefold() == inside.casefold()), None)
    if before is None:
        conn.execute("INSERT OR IGNORE INTO folders VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (library.id, volume_id, inside, library.name, library.watched, library.watch_faces, library.role))
    else:
        conn.execute("UPDATE folders SET id = ? WHERE id = ?", (library.id, before))
        conn.execute("UPDATE id_map SET library_id = ? WHERE library_id = ?", (library.id, before))
    conn.commit()
    return conn.execute("SELECT volume_id, path FROM main.folders WHERE id = ?", (library.id,)).fetchone()


def knows(root: Path) -> bool:
    """Whether the app-wide index already holds this folder."""
    index = app_data_dir() / "index.sqlite3"
    if not index.exists():
        return False
    with closing(sqlite3.connect(index)) as conn:
        return conn.execute("SELECT 1 FROM folders WHERE id = ?", (_library(root).id,)).fetchone() is not None


def open_unified(root: Path, factory: type[sqlite3.Connection], busy_ms: int) -> sqlite3.Connection:
    library = _library(root)
    index = build_index()
    conn = sqlite3.connect(index.as_uri(), uri=True, factory=factory)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout = {busy_ms}")
        conn.execute("PRAGMA foreign_keys = ON")
        # One file for the whole app, opened afresh by every request: mapped, pages the system
        # already holds are read without a copy each.
        conn.execute("PRAGMA mmap_size = 1073741824")
        conn.execute("ATTACH DATABASE ? AS old", (f"{_template().as_uri()}?mode=ro",))
        folder = conn.execute("SELECT volume_id, path FROM main.folders WHERE id = ?", (library.id,)).fetchone()
        if folder is None:
            folder = _add_folder(conn, library)
        _bring_up_to_date(conn, index)
        conn.folder_id, conn.folder_path = library.id, folder["path"]
        conn.volume_id = folder["volume_id"]
        conn.key_prefix = f"{folder['path'].casefold()}/" if folder["path"] else ""
        _create_views(conn, library.id, folder["path"])
    except BaseException:
        conn.close()
        raise
    return conn


_up_to_date: set[str] = set()


def _bring_up_to_date(conn: sqlite3.Connection, index: Path) -> None:
    """Tables and columns added after an index was built: it has no migrations, so they are made
    here, once per process (a read finds them; only the first open after an update writes)."""
    from mediamind.store.db import IGNORED_FILES_DDL, add_learn_column  # db imports this module

    if str(index) in _up_to_date:
        return
    if conn.execute("SELECT 1 FROM main.sqlite_master WHERE name = 'ignored_files'").fetchone() is None:
        conn.executescript(IGNORED_FILES_DDL.format(schema="main."))
    if "learn" not in {r["name"] for r in conn.execute("PRAGMA main.table_info(face_assignments)")}:
        add_learn_column(conn, "main.face_assignments")
    _up_to_date.add(str(index))


_column_names: dict[str, list[str]] = {}  # the template's schema is the code's: it never changes while running


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    if table not in _column_names:
        _column_names[table] = [r["name"] for r in conn.execute(f"PRAGMA old.table_info({table})")]
    return _column_names[table]


def _create_views(conn: sqlite3.Connection, library_id: str, folder_path: str) -> None:
    folder = _quote(library_id)

    def view(table: str, source: str, **replaced: str) -> None:
        """A view with the old table's columns, in its order."""
        columns = ", ".join(f"{replaced.get(c, 't.' + c)} AS {c}" for c in _columns(conn, table))
        conn.execute(f"CREATE TEMP VIEW {table} AS SELECT {columns} FROM {source}")

    def under(alias: str) -> tuple[str, str]:
        """(SQL test that `alias.path_key` is inside the folder, SQL for the path inside it)."""
        test = f"{alias}.volume_id = {conn.volume_id}"
        if not conn.key_prefix:
            return test, f"{alias}.path"
        # A range, not LIKE: folder names hold _ and %, and the index serves a range. "0" follows "/".
        test += (f" AND {alias}.path_key >= {_quote(conn.key_prefix)}"
                 f" AND {alias}.path_key < {_quote(conn.key_prefix[:-1] + '0')}")
        return test, f"substr({alias}.path, {len(folder_path) + 2})"

    inside, rel = under("t")
    for table in ("files", "manual_tags", "no_face_kept"):
        view(table, f"main.{table} t WHERE {inside}", path=rel)
    # A join, not `file_id IN (the folder's files)`: that listed every file of the folder again for each
    # question about one face (2 ms at 6,000 files, more on a bigger folder), so naming 200 faces took
    # 2.5 s. Joined, SQLite starts from the face or from the folder, whichever the question gives it.
    view("faces", f"main.faces t JOIN main.files home ON home.id = t.file_id AND {under('home')[0]}")
    # The UNION makes SQLite start from this folder's people, not from every person of the app: a
    # People page opens every folder.
    view("persons",
         f"main.persons t LEFT JOIN main.person_folders pf ON pf.person_id = t.id AND pf.folder_id = {folder} "
         f"WHERE t.id IN (SELECT person_id FROM main.person_folders WHERE folder_id = {folder} "
         "UNION SELECT person_id FROM temp.faces)",
         membership="pf.membership", primary_folder_path="pf.primary_folder_path")
    view("rejected_face_regions", "main.rejected_face_regions t")
    view("ignored_files", "main.ignored_files t")
    for table in ("face_assignments", "rejected_matches"):
        view(table, f"main.{table} t WHERE t.person_id IN (SELECT id FROM temp.persons)")
    view("rejected_person_files", "main.rejected_person_files t WHERE t.person_id IN (SELECT id FROM temp.persons)",
         id="t.rowid")
    view("dismissed_merge_suggestions",
         "main.dismissed_merge_suggestions t WHERE t.person_a_id IN (SELECT id FROM temp.persons) "
         "AND t.person_b_id IN (SELECT id FROM temp.persons)", id="t.rowid")
    # For looking up one file's assignments, never for listing them all. The view above lists the
    # folder's people again on every query: 9 ms per face, a minute of each scan in a folder of
    # a few thousand faces. This one asks only about the people on the rows it found.
    conn.execute(
        "CREATE TEMP VIEW face_assignments_of_content AS SELECT "
        + ", ".join(f"t.{c} AS {c}" for c in _columns(conn, "face_assignments"))
        + " FROM main.face_assignments t WHERE "
        f"EXISTS (SELECT 1 FROM main.person_folders pf WHERE pf.folder_id = {folder} AND pf.person_id = t.person_id) "
        "OR EXISTS (SELECT 1 FROM main.faces f JOIN main.files fi ON fi.id = f.file_id "
        f"WHERE f.person_id = t.person_id AND {under('fi')[0]})")

    for table in OF_A_FOLDER:
        view(table, f"main.{table} t WHERE t.folder_id = {folder}")
    # What was found in a picture's content is the same wherever it is scanned from. Folders that
    # each found it before the move to one index: the newest answer counts.
    conn.execute("DROP VIEW temp.embeddings")
    view("embeddings",
         "main.embeddings t WHERE t.folder_id = (SELECT e.folder_id FROM main.embeddings e "
         "WHERE e.content_hash = t.content_hash AND e.provider_id = t.provider_id ORDER BY e.id DESC LIMIT 1)")
    for table in FROM_TEMPLATE:
        view(table, f"old.{table} t")
