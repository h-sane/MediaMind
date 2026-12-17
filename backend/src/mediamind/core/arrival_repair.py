"""Puts right what was recorded about new files before the watcher waited for downloads to finish:
matches made while a file was empty or half there, and real copies found by an older engine that
never put them on the Duplicates page. Run by `mediamind inbox clean`; safe to run again."""

from __future__ import annotations

import logging
import os
from pathlib import Path

from mediamind.core import arrivals, placement
from mediamind.core.reachability import is_root_reachable
from mediamind.store import duplicates as duplicates_store
from mediamind.store import fingerprints, inbox_writes
from mediamind.store import global_people as gp_store
from mediamind.store.db import open_library_db

logger = logging.getLogger(__name__)


def _size(path: str) -> int | None:
    try:
        return os.stat(path).st_size
    except OSError:
        return None


def clean(registry, dry_run: bool) -> dict:
    out = {"matched_while_empty": 0, "matched_while_downloading": 0, "empty_fingerprints": 0,
           "empty_files_on_duplicates_pages": 0, "real_copies_added_to_duplicates": 0}
    libs = {lib.id: lib for lib in registry.list()}
    on_page: dict[str, list] = {}
    gp = gp_store.open_global_db()
    try:
        out["empty_fingerprints"] = fingerprints.forget_empty(gp, dry_run)
        for r in gp.execute("SELECT * FROM arrival_copies WHERE resolved IS NULL").fetchall():
            lib = libs.get(r["library_id"])
            now = _size(r["path"]) if lib is not None and is_root_reachable(lib.root) else None
            if r["size"] == 0:
                out["matched_while_empty"] += 1
                how = "empty"
            elif now is not None and r["size"] and now != r["size"]:
                out["matched_while_downloading"] += 1
                how = "unfinished"
            else:
                if now is not None and placement.within(r["other_path"], str(lib.root)) and os.path.isfile(r["other_path"]):
                    on_page.setdefault(lib.id, []).append(r)
                continue
            if not dry_run:
                inbox_writes.resolve_arrival_copy(gp, r["id"], how)
        gp.commit()
    finally:
        gp.close()

    for lib in libs.values():
        if not is_root_reachable(lib.root):
            continue
        try:
            conn = open_library_db(lib.root)
        except Exception:
            logger.exception("inbox clean: a folder's index could not be opened")
            continue
        try:
            out["empty_files_on_duplicates_pages"] += duplicates_store.drop_empty_members(conn, dry_run)
            found = []
            for r in on_page.get(lib.id, []):
                try:
                    new = arrivals._member(conn, lib.root, Path(r["path"]).relative_to(lib.root).as_posix())
                    old = arrivals._member(conn, lib.root, Path(r["other_path"]).relative_to(lib.root).as_posix())
                except ValueError:
                    continue
                if new and old and new["size"] and old["size"]:
                    found.append((new, old, "exact" if r["kind"] == "exact" else "near"))
            if found:
                out["real_copies_added_to_duplicates"] += len(found) if dry_run else duplicates_store.add_found(conn, found, arrivals._keeper)
        finally:
            conn.close()
    logger.info("inbox clean (%s): %s", "dry run" if dry_run else "applied", out)
    return out
