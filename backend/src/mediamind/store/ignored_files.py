"""Files the user ignored whole: "Ignore this file" in Who's who.

An ignored file's faces count for nothing: they are taken out of the index at once, and no scan
puts them back (store/rejected_faces.regions_for answers "all of it" for an ignored file). So the
file leaves people's counts, the sort, Suggestions and the questions. It is listed on its own
("Ignored files"), from where it can be moved somewhere else or brought back, and it stays out of
duplicates and of "No faces found".

Keyed by content hash, like the face answers: a rescan, a rename or a move (into another watched
folder too) keeps it ignored. The file on disk is never touched here.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from mediamind.store.file_lookup import file_rows_for

# What the lists below add to a query on `files fi`: leave out ignored files.
NOT_IGNORED = "NOT EXISTS (SELECT 1 FROM ignored_files ig WHERE ig.content_hash = fi.content_hash)"


def is_ignored(conn: sqlite3.Connection, content_hash: str | None) -> bool:
    if not content_hash:
        return False
    return conn.execute("SELECT 1 FROM ignored_files WHERE content_hash = ?", (content_hash,)).fetchone() is not None


def _hashes(conn: sqlite3.Connection, paths: list[str]) -> dict[str, str]:
    """path -> content hash, for the paths this folder's index knows and has hashed."""
    return {r["path"]: r["content_hash"] for r in file_rows_for(conn, paths, "path, content_hash") if r["content_hash"]}


def ignore(conn: sqlite3.Connection, paths: list[str]) -> list[str]:
    """Ignore these files (library-relative). Their faces, in every folder that holds the same
    content, leave the index now, with the questions about them. Returns the paths ignored;
    one not indexed or not read yet is left out."""
    found = _hashes(conn, paths)
    now = time.time()
    for content_hash in set(found.values()):
        conn.execute("INSERT OR REPLACE INTO main.ignored_files (content_hash, ignored_at) VALUES (?, ?)",
                     (content_hash, now))
        # main.files: on the one index, the same picture in another folder goes too.
        conn.execute("DELETE FROM main.faces WHERE file_id IN (SELECT id FROM main.files WHERE content_hash = ?)",
                     (content_hash,))
    conn.commit()
    return [p for p in paths if p in found]


def restore(conn: sqlite3.Connection, root: Path, paths: list[str]) -> list[str]:
    """Stop ignoring these files: their faces come back from what the scan already found (no face
    model needed), with the names they had. Returns the paths brought back."""
    from mediamind.core.ingest import ingest_path  # imports modules that import this one

    found = _hashes(conn, paths)
    for content_hash in set(found.values()):
        conn.execute("DELETE FROM main.ignored_files WHERE content_hash = ?", (content_hash,))
    conn.commit()
    for path, content_hash in found.items():
        providers = [r["provider_id"] for r in conn.execute(
            "SELECT DISTINCT provider_id FROM embeddings WHERE content_hash = ?", (content_hash,))]
        for provider_id in providers:
            ingest_path(conn, root, root / path, provider=None, provider_id=provider_id, warm_thumbnail=False)
    return list(found)


def ignored_files(conn: sqlite3.Connection, under: str | None = None) -> list[dict]:
    """The ignored files in this folder (or under one of its folders), newest first."""
    prefix = under.strip("/").replace("\\", "/") + "/" if under and under.strip("/") else None
    rows = conn.execute(
        """
        SELECT fi.id, fi.path, fi.kind, fi.size, ig.ignored_at FROM files fi
        JOIN ignored_files ig ON ig.content_hash = fi.content_hash
        ORDER BY ig.ignored_at DESC, fi.path COLLATE NOCASE
        """
    ).fetchall()
    return [{"file_id": r["id"], "path": r["path"], "kind": r["kind"], "size": r["size"], "ignored_at": r["ignored_at"]}
            for r in rows if not prefix or r["path"].replace("\\", "/").startswith(prefix)]
