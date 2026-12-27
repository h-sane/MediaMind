"""Look for faces again in chosen files: Who's who, No faces found.

A file the scan never got through (the drive was slow, the index was busy, the app closed) is
tried again by itself a few times (`Sweeper`), and any file there can be scanned again by hand.
Files are only read. What was found before is never thrown away: only "no face here" is looked
at again.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Callable

from mediamind.core import downloading, face_pictures, folder_choices, placement
from mediamind.core.concurrency import MAX_FILE_TIMEOUT_SECONDS, TIMED_OUT, run_with_timeout
from mediamind.core.faces.engine import extract_file_faces
from mediamind.core.faces.scan import MAX_LEAKED_STALL_THREADS, SECOND_CHANCE_TIMEOUT_SECONDS, file_facts
from mediamind.core.ingest import _match_faces_to_existing_persons, lookup_file_cache, store_file_cache
from mediamind.core.reachability import is_root_reachable
from mediamind.core.scanner import ScannedFile, kind_of
from mediamind.core.video_file import why_not
from mediamind.providers.base import FaceProvider
from mediamind.store.db import library_index_exists, open_library_db, when_free
from mediamind.store.embeddings import CachedFace, get_cached_faces, put_cached_faces
from mediamind.store.file_lookup import file_row_for
from mediamind.store.rejected_faces import WHOLE_FILE, clear_regions, is_rejected, regions_for
from mediamind.store.unprocessed import forget_unprocessed, note_unprocessed

logger = logging.getLogger("mediamind.faces.rescan")

HARD_MIN_FACE_SIZE = 20  # the closer look's own rules decide below the usual 40 px

SWEEP_FIRST_SECONDS = 180.0  # after the start, when the watcher has caught up
SWEEP_EVERY_SECONDS = 1800.0


def not_scanned(conn: sqlite3.Connection, under: str | None = None, retry_only: bool = False) -> list[str]:
    """Pictures and videos the scan never got through; `retry_only`: those worth another try."""
    return [f["path"] for f in placement.no_face_files(conn, under)
            if not f["scanned"] and (f["retry"] or not retry_only)]


def make_rescan_runner(library_root: Path, paths: list[str], provider_factory: Callable[[], FaceProvider],
                       provider_id: str, teach_after: Callable[[sqlite3.Connection], object] | None = None,
                       restore_ignored: bool = False, thorough: bool = False):
    """A job runner over `paths` (library-relative). A file that takes too long goes to the end of
    the line and gets one long, patient try there. `restore_ignored`: files the user picked by hand
    whose every face was once answered "not a face" get those answers taken back, so the faces
    come to review again; otherwise they stay answered and are counted as `ignored`. `thorough`: a file
    with no stored faces gets the provider's closer look instead of the usual pass (a file picked by hand
    has already had the usual pass and found nobody)."""

    def runner(ctx) -> dict:
        stats = {"files": len(paths), "found": 0, "faces": 0, "no_face": 0, "unreadable": 0,
                 "ignored": 0, "restored": 0, "arriving": 0}
        limiter = threading.Semaphore(MAX_LEAKED_STALL_THREADS)
        provider: FaceProvider | None = None
        new_faces = 0

        def one(conn, rel: str, timeout: float) -> str | None:
            """None when done, else the reason it could not be."""
            nonlocal provider, new_faces
            path = library_root / rel
            if folder_choices.duplicates_only_at(path) is not None:
                return None  # set aside since this was asked
            listed = run_with_timeout(path.stat, 30.0, limiter)
            if listed is TIMED_OUT:
                return "read_timeout"
            scanned = ScannedFile(path=path, kind=kind_of(path), size=listed.st_size, mtime=listed.st_mtime)
            if downloading.is_arriving(scanned):
                stats["arriving"] += 1
                downloading.hand_over(library_root, [str(path)])
                return None
            if scanned.size == 0:
                return "empty"
            known = lookup_file_cache(conn, library_root, scanned, accept_sampled=True)
            if known is not None:
                file_id, content_hash = known.file_id, known.content_hash
            else:
                facts = run_with_timeout(lambda: file_facts(scanned), timeout, limiter)
                if facts is TIMED_OUT:
                    return "read_timeout"
                file_id = when_free(conn, lambda: store_file_cache(conn, library_root, scanned, *facts))
                content_hash = facts[0]
            faces = get_cached_faces(conn, content_hash, provider_id)
            if not faces:
                if provider is None:
                    provider = provider_factory()
                    provider.prepare()
                found = run_with_timeout(
                    lambda: extract_file_faces(scanned, provider, hard=thorough,
                                               **({"min_face_size": HARD_MIN_FACE_SIZE} if thorough else {})),
                    timeout, limiter)
                if found is TIMED_OUT:
                    return "decode_timeout"
                if not found.decoded_ok:
                    return why_not(path)
                face_pictures.keep_found(content_hash, found.faces)
                faces = [CachedFace(frame_no=f.frame_no, bbox=f.bbox, embedding=f.embedding) for f in found.faces]
                when_free(conn, lambda: put_cached_faces(conn, content_hash, provider_id, faces))
            regions = regions_for(conn, content_hash, provider_id)
            kept = [f for f in faces if not is_rejected(regions, f.bbox, f.frame_no)]
            if not kept and faces and WHOLE_FILE not in regions:
                if restore_ignored:
                    when_free(conn, lambda: clear_regions(conn, content_hash, provider_id))
                    kept = faces
                    stats["restored"] += 1
                else:
                    stats["ignored"] += 1
            if kept:
                added, _ = when_free(conn, lambda: _match_faces_to_existing_persons(
                    conn, file_id, content_hash, kept, provider_id))
                new_faces += added
                stats["found"] += 1
                stats["faces"] += len(kept)
            else:
                stats["no_face"] += 1
            when_free(conn, lambda: forget_unprocessed(conn, rel))
            return None

        def attempt(conn, rel: str, timeout: float) -> str | None:
            try:
                return one(conn, rel, timeout)
            except FileNotFoundError:
                return None  # gone from disk: the page drops it by itself
            except Exception:
                conn.rollback()
                logger.warning("rescan: could not look for faces in %s", rel, exc_info=True)
                return "read_error"

        def give_up(conn, rel: str, why: str) -> None:
            stats["unreadable"] += 1
            path = library_root / rel
            row = file_row_for(conn, rel, "kind, size")
            when_free(conn, lambda: note_unprocessed(conn, rel, row["kind"] if row else kind_of(path),
                                                     row["size"] if row else 0, why))

        with closing(open_library_db(library_root)) as conn:
            later: list[tuple[str, str]] = []
            for n, rel in enumerate(paths):
                if ctx.cancelled():
                    return stats
                ctx.report_progress(n, len(paths), "detecting", detail=Path(rel).name, stats=stats)
                why = attempt(conn, rel, MAX_FILE_TIMEOUT_SECONDS)
                if why in ("read_timeout", "decode_timeout"):
                    later.append((rel, why))
                elif why:
                    give_up(conn, rel, why)
            for n, (rel, why) in enumerate(later):
                if ctx.cancelled():
                    break
                ctx.report_progress(n, len(later), "retrying", detail=Path(rel).name, stats=stats)
                why = attempt(conn, rel, SECOND_CHANCE_TIMEOUT_SECONDS)
                if why:
                    give_up(conn, rel, why)
            ctx.report_progress(len(paths), len(paths), "sorting", stats=stats)
            if new_faces and teach_after is not None:
                teach_after(conn)
        logger.info("rescan: %d files, faces in %d, none in %d, %d could not be scanned",
                    len(paths), stats["found"], stats["no_face"], stats["unreadable"])
        return {**stats, "rescan": True}

    return runner


class Sweeper:
    """Every half hour, the files of watched folders whose faces were never looked for are scanned,
    up to `TRIES` times each. In a folder that never had a full scan, only those that arrived while it
    was watched (the app may have closed before it got to their faces): the rest wait for the user's first."""

    def __init__(self, registry, start_job: Callable[[object, list[str]], object], busy=lambda: False) -> None:
        self._registry, self._start_job, self._busy = registry, start_job, busy
        self._stop = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._run, name="faces-sweeper", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        wait = SWEEP_FIRST_SECONDS
        while not self._stop.wait(wait):
            wait = SWEEP_EVERY_SECONDS if self.round() else 60.0

    def round(self) -> bool:
        """False when something else is running: asked again in a minute."""
        if self._busy():
            return False
        for lib in self._registry.list():
            if not (lib.watched and lib.watch_faces):
                continue
            try:
                root = Path(lib.root)
                if not is_root_reachable(root) or not library_index_exists(root):
                    continue
                with closing(open_library_db(root)) as conn:
                    paths = not_scanned(conn, retry_only=True)
                    if paths and conn.execute("SELECT 1 FROM scans WHERE type = 'faces' LIMIT 1").fetchone() is None:
                        arrived = {r[0] for r in conn.execute("SELECT path FROM watch_arrivals")}
                        paths = [p for p in paths if p in arrived]
                if paths:
                    logger.info("rescan: %d files of a watched folder were never scanned for faces; scanning them", len(paths))
                    self._start_job(lib, paths)
            except Exception:
                logger.warning("rescan: a folder was left out of the sweep", exc_info=True)
        return True

