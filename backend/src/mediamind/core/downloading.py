"""Files on their way in: a download or copy another program is still writing.

Such a file is no scan's business. It is not read, not indexed, not compared and not listed as
broken; it is shown as downloading (`GET /v1/downloading`) and taken in once it is whole
(core/watcher_settle.py). Every place that reads files by itself asks here first.

A file that stopped half way long ago is not on its way in, it is damaged: scans keep it, with the
reason, under Not scanned.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import Callable

from mediamind.core.concurrency import TIMED_OUT, run_with_timeout
from mediamind.core.drives import read_workers
from mediamind.core.scanner import KIND_VIDEO, ScannedFile
from mediamind.core.shared_open import held_for_writing
from mediamind.core.video_file import ends_whole, unfinished

logger = logging.getLogger("mediamind.downloading")

# A file nobody is writing that has not changed for this long and is still not whole is damaged,
# not downloading. One that goes on after all is read again once it is whole.
DAMAGED_PICTURE_SECONDS = 600.0
DAMAGED_VIDEO_SECONDS = 3600.0
_PROBE_SECONDS = 10.0
_BATCH = 32  # files one worker looks at before it reports

hand_over = lambda root, paths: None  # noqa: E731  (set by the app: the watcher waits for them)


def damaged_after(kind: str) -> float:
    return DAMAGED_VIDEO_SECONDS if kind == KIND_VIDEO else DAMAGED_PICTURE_SECONDS


def is_arriving(f: ScannedFile, known: bool = False) -> bool:
    """Whether `f` is still being written. `known`: the index holds it with this size and date, so
    a program that has it open is not downloading it unless it is not whole either."""
    recent = time.time() - f.mtime < damaged_after(f.kind)
    held = held_for_writing(f.path)
    if held and not (known and f.size):
        return True
    if not held and (not recent or ends_whole(f.path)):
        return False
    return unfinished(f.path) is not None


def _ask(item: tuple[ScannedFile, bool]) -> bool:
    try:
        return is_arriving(*item)
    except Exception:  # gone or unreadable: the scan itself says so
        return False


def _ask_all(batch: list[tuple[ScannedFile, bool]]) -> list[bool]:
    """`_ask` for each, with one helper thread for as many as go well: a thread per file kept every
    other thread of the engine waiting (2026-12-27: 8,000 fresh files, a minute without an answer).
    A file whose read stands still is left to the scan, which says so."""
    out: list[bool] = []
    while len(out) < len(batch):
        box: list[bool] = []

        def go(rest=batch[len(out):], box=box) -> None:
            until = time.monotonic() + _PROBE_SECONDS / 4
            for item in rest:
                box.append(_ask(item))
                if time.monotonic() > until:
                    return

        stuck = run_with_timeout(go, _PROBE_SECONDS) is TIMED_OUT
        out += box[:]
        if stuck and len(out) < len(batch):
            out.append(False)
    return out


def set_apart(root: Path, files: list[ScannedFile], conn: sqlite3.Connection,
              progress: Callable[[int, int], None] | None = None,
              cancelled: Callable[[], bool] = lambda: False) -> tuple[list[ScannedFile], list[ScannedFile]]:
    """(what a scan may read, what is still arriving). Only files that are new, changed, empty or
    recent are looked at: the rest of a large folder costs nothing. When `cancelled`, everything
    counts as readable: the caller stops there."""
    index = {os.path.normcase(r["path"]): (r["size"], r["mtime"]) for r in conn.execute("SELECT path, size, mtime FROM files")}
    now = time.time()
    ask: list[tuple[ScannedFile, bool]] = []
    for f in files:
        if not f.is_media:
            continue
        have = index.get(os.path.normcase(f.path.relative_to(root).as_posix()))
        known = have is not None and have[0] == f.size and abs(have[1] - f.mtime) <= 1.0
        if not known or not f.size or now - f.mtime < damaged_after(f.kind):
            ask.append((f, known))

    if not ask:
        return files, []
    away: set[Path] = set()
    batches = [ask[i:i + _BATCH] for i in range(0, len(ask), _BATCH)]
    with ThreadPoolExecutor(read_workers(root)) as pool:
        answers = pool.map(lambda batch: [] if cancelled() else _ask_all(batch), batches)
        for i, (batch, got) in enumerate(zip(batches, answers)):
            away.update(f.path for (f, _), yes in zip(batch, got) if yes)
            if progress is not None and not cancelled():
                progress(min(len(ask), (i + 1) * _BATCH), len(ask))
    if cancelled():
        return files, []
    if not away:
        return files, []
    arriving = [f for f in files if f.path in away]
    logger.info("%d files of %s are still downloading; left out until they are whole", len(arriving), root)
    hand_over(root, [str(f.path) for f in arriving])
    return [f for f in files if f.path not in away], arriving


def shown(ctx) -> Callable[[int, int], None]:
    """`set_apart`'s progress on a job's own line."""
    return lambda done, total: ctx.report_progress(
        done, total, "reading", detail=f"{done} of {total} new files checked for unfinished downloads")


def forget(registry, paths: list[str]) -> int:
    """Take what the indexes hold of files that are only partly there out again: recorded by an
    earlier scan, or left by another file of the same name. Returns how many were known."""
    from mediamind.core import ignored_folders
    from mediamind.store import fingerprints, unfinished_files
    from mediamind.store import global_people as gp_store
    from mediamind.store.db import library_index_exists, open_library_db, when_free

    paths = [p for p in paths if unfinished(p) is not None]
    if not paths:
        return 0
    fingerprints.flush()
    dropped: set[str] = set()
    touched: list[str] = []
    for lib in registry.list():
        rels = {Path(p).relative_to(lib.root).as_posix(): p for p in paths if Path(p).is_relative_to(lib.root)}
        if not rels or not library_index_exists(lib.root):
            continue
        with closing(open_library_db(lib.root)) as conn:
            gone = when_free(conn, lambda: unfinished_files.forget(conn, list(rels)))
        if gone:
            dropped.update(rels[r] for r in gone)
            touched.append(lib.id)
    with closing(gp_store.open_global_db()) as gp:
        pairs = when_free(gp, lambda: unfinished_files.forget_shared(gp, paths))
    if touched or pairs:
        ignored_folders._refresh(registry, touched)
        logger.info("%d files still downloading taken out of the index, with %d copy matches", len(dropped), pairs)
    return len(dropped) or pairs
