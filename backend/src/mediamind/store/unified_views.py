"""Reading one folder out of the app-wide index (docs/ONE_INDEX_BLUEPRINT.md, stage 3a).

The connection opens `index.sqlite3` and creates TEMP views named like a folder index's tables, so
the read SQL written for folder indexes runs unchanged. It is read-only until stage 3b.

Every folder-index table has one of three treatments:
- narrowed from the new database to this folder (files, faces, persons and the answers);
- read from the old folder index, because it is not migrated yet and holds no ids;
- read from the old folder index with its old ids translated through `id_map`.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from mediamind.config import app_data_dir, library_index_db_path

BY_CONTENT = ("face_assignments", "rejected_matches", "rejected_person_files")
NARROWED = ("files", "faces", "persons", "rejected_face_regions", "manual_tags", "no_face_kept",
            "dismissed_merge_suggestions", *BY_CONTENT)
FROM_OLD = ("meta", "embeddings", "scans", "duplicate_groups", "duplicate_members", "dedupe_dismissals",
            "duplicate_flags", "organize_actions", "manifest_entries", "unprocessed_files",
            "watch_arrivals", "video_signatures")
TRANSLATED = ("pending_matches", "route_choices", "folder_bindings", "folder_binding_members",
              "binding_suggestions")


class NotInIndex(RuntimeError):
    pass


def _quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _library_id(root: Path) -> str:
    from mediamind.core.libraries import LibraryRegistry  # imports modules that import the doors

    # ponytail: reads libraries.json on every open; cache by mtime if profiling shows it
    wanted = library_index_db_path(root)
    for library in LibraryRegistry().list():
        if library_index_db_path(library.root) == wanted:
            return library.id
    raise NotInIndex(f"{root.name} is not a registered folder")


def _old_index(root: Path) -> Path:
    """The folder's own index, or an empty one for a folder that never had one."""
    path = library_index_db_path(root)
    if path.exists():
        return path
    from mediamind.store.db import open_db

    empty = app_data_dir() / "library_index" / "empty.db"
    open_db(empty).close()
    return empty


def open_unified(root: Path, factory: type[sqlite3.Connection]) -> sqlite3.Connection:
    index = app_data_dir() / "index.sqlite3"
    if not index.exists():
        raise NotInIndex("The combined index has not been built yet (mediamind index migrate --apply)")
    library_id = _library_id(root)
    conn = sqlite3.connect(index.as_uri(), uri=True, factory=factory)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 30000")
        conn.execute("ATTACH DATABASE ? AS old", (f"{_old_index(root).as_uri()}?mode=ro",))
        folder = conn.execute("SELECT volume_id, path FROM main.folders WHERE id = ?", (library_id,)).fetchone()
        if folder is None:
            raise NotInIndex(f"{root.name} was added after the combined index was built")
        conn.volume_id = folder["volume_id"]
        conn.key_prefix = f"{folder['path'].casefold()}/" if folder["path"] else ""
        _create_views(conn, library_id, folder["path"])
        conn.execute("PRAGMA query_only = ON")
    except BaseException:
        conn.close()
        raise
    return conn


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [r["name"] for r in conn.execute(f"PRAGMA old.table_info({table})")]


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
    view("faces", "main.faces t WHERE t.file_id IN (SELECT id FROM temp.files)")
    view("persons",
         f"main.persons t LEFT JOIN main.person_folders pf ON pf.person_id = t.id AND pf.folder_id = {folder} "
         "WHERE pf.person_id IS NOT NULL OR t.id IN (SELECT person_id FROM temp.faces)",
         membership="pf.membership", primary_folder_path="pf.primary_folder_path")
    view("rejected_face_regions", "main.rejected_face_regions t")
    for table in ("face_assignments", "rejected_matches"):
        view(table, f"main.{table} t WHERE t.person_id IN (SELECT id FROM temp.persons)")
    view("rejected_person_files", "main.rejected_person_files t WHERE t.person_id IN (SELECT id FROM temp.persons)",
         id="t.rowid")
    view("dismissed_merge_suggestions",
         "main.dismissed_merge_suggestions t WHERE t.person_a_id IN (SELECT id FROM temp.persons) "
         "AND t.person_b_id IN (SELECT id FROM temp.persons)", id="t.rowid")

    for table in FROM_OLD:
        view(table, f"old.{table} t")

    def mapped(kind: str, column: str) -> str:
        return (f"main.id_map {kind} ON {kind}.library_id = {folder} AND {kind}.kind = '{kind}' "
                f"AND {kind}.old_id = {column} AND {kind}.new_id <> 0")

    def mapped_list(kind: str, column: str) -> str:
        # CROSS JOIN keeps the list's own order.
        return (f"(SELECT json_group_array(m.new_id) FROM json_each({column}) j CROSS JOIN main.id_map m "
                f"WHERE m.library_id = {folder} AND m.kind = '{kind}' AND m.old_id = j.value AND m.new_id <> 0)")

    view("pending_matches",
         f"old.pending_matches t JOIN {mapped('face', 't.face_id')} JOIN {mapped('person', 't.person_id')}",
         face_id="face.new_id", person_id="person.new_id")
    view("route_choices",
         f"old.route_choices t JOIN {mapped('file', 't.file_id')} JOIN {mapped('person', 't.person_id')}",
         file_id="file.new_id", person_id="person.new_id")
    view("folder_binding_members", f"old.folder_binding_members t JOIN {mapped('person', 't.person_id')}",
         person_id="person.new_id")
    view("folder_bindings", "old.folder_bindings t",
         accepted_outlier_file_ids=mapped_list("file", "t.accepted_outlier_file_ids"))
    view("binding_suggestions", "old.binding_suggestions t",
         person_ids=mapped_list("person", "t.person_ids"),
         outlier_file_ids=mapped_list("file", "t.outlier_file_ids"))
