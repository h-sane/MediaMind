"""Files moved or renamed outside MediaMind (in Explorer), also while it was not running.

Such a file is in the index already, at a place where it no longer is. Its record goes along to
where it turned up, faces and names included (core/reindex.py), and nothing is read again; only a
file the index does not know is treated as new. A file still at its old place was copied, not
moved, and is new.
"""

from __future__ import annotations

import json
import logging
import os
from contextlib import closing
from pathlib import Path
from typing import Callable

from mediamind.core.hashing import is_sampled, hash_file, sampled_hash
from mediamind.core.reachability import is_root_reachable
from mediamind.store import fingerprints
from mediamind.store import global_people as gp_store
from mediamind.store.db import reads_unified
from mediamind.store.file_lookup import same_date
from mediamind.store.unified_overview import app_wide, folders_holding

logger = logging.getLogger("mediamind.moved")


def _gone(path: str, root: Path) -> bool:
    """Not there any more, on a drive that answers: a locked vault has moved nothing."""
    try:
        os.stat(path)
        return False
    except (FileNotFoundError, NotADirectoryError):
        return is_root_reachable(root) and root.is_dir()
    except OSError:
        return False


def _same_file(old: dict, path: str, size: int) -> bool:
    """Name, size and date together name a file; under a new name its bytes are compared."""
    if os.path.basename(old["at"]).casefold() == os.path.basename(path).casefold():
        return True
    try:
        h = old["content_hash"]
        return (sampled_hash(Path(path), size) if is_sampled(h) else hash_file(Path(path))) == h
    except OSError:
        return False


def follow(registry, paths: list[str], needs_faces: Callable[[str], bool] = lambda path: False) -> list[str]:
    """Bring the index along with those of `paths` that were moved here, and return the rest: files
    to take in as new. A moved file whose faces were never looked for, now somewhere they are
    (`needs_faces`), is in the rest too: its record has moved, and only its faces are missing."""
    if not reads_unified():
        return paths
    stats: dict[str, os.stat_result] = {}
    for p in paths:
        try:
            stats[p] = os.stat(p)
        except OSError:
            pass
    sizes = sorted({st.st_size for st in stats.values() if st.st_size})
    if not sizes:
        return paths
    libs = {lib.id: lib for lib in registry.list()}
    by_size: dict[int, list[dict]] = {}
    with closing(app_wide()) as conn:
        holding = folders_holding(conn)
        bases = {r["id"]: r["path"] for r in conn.execute("SELECT id, path FROM folders")}
        for r in conn.execute("SELECT volume_id, path, path_key, size, mtime, content_hash FROM files"
                              " WHERE content_hash IS NOT NULL AND size IN (SELECT value FROM json_each(?))", (json.dumps(sizes),)):
            lib = next((libs[i] for i in holding(r["volume_id"], r["path_key"]) if i in libs), None)
            if lib is None:
                continue
            base = bases[lib.id]
            rel = r["path"][len(base) + 1:] if base else r["path"]
            by_size.setdefault(r["size"], []).append({**dict(r), "root": Path(lib.root), "at": str(Path(lib.root) / rel)})
        looked = {r[0] for r in conn.execute("SELECT DISTINCT content_hash FROM embeddings WHERE content_hash IN"
                                             " (SELECT value FROM json_each(?))",
                                             (json.dumps(sorted({r["content_hash"] for rs in by_size.values() for r in rs})),))}

    pairs: list[tuple[str, str]] = []
    rest: list[str] = []
    taken: set[str] = set()
    for p in paths:
        st = stats.get(p)
        known = by_size.get(st.st_size, []) if st else []
        here = os.path.normcase(os.path.normpath(p))
        if not known or any(os.path.normcase(os.path.normpath(r["at"])) == here for r in known):
            rest.append(p)
            continue
        name = os.path.basename(p).casefold()
        olds = sorted((r for r in known if r["at"] not in taken and same_date(r["mtime"], st.st_mtime)),
                      key=lambda r: os.path.basename(r["at"]).casefold() != name)
        old = next((r for r in olds if _gone(r["at"], r["root"]) and _same_file(r, p, st.st_size)), None)
        if old is None:
            rest.append(p)
            continue
        taken.add(old["at"])
        pairs.append((old["at"], p))
        if needs_faces(p) and old["content_hash"] not in looked:
            rest.append(p)
    if pairs:
        from mediamind.core.reindex import reindex_moved

        reindex_moved(registry, pairs)
        with closing(gp_store.open_global_db()) as gp:
            fingerprints.move_paths(gp, pairs, libs.values())
        logger.info("%d of %d file(s) were moved here outside the app: their records came along, %d still to read",
                    len(pairs), len(paths), len(rest))
    return rest
