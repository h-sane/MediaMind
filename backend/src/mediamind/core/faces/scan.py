"""Face scan pipeline: hash → cache-or-detect → cluster → persist.

Mirrors _make_dedupe_runner's shape from api/routes/scans.py.
Per-file commits to the embedding cache mean a cancelled scan can be resumed:
on the next run, only files not yet in the cache need re-detection.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from contextlib import closing
from pathlib import Path
from typing import Callable

import numpy as np

from mediamind.core import downloading, face_pictures, folder_choices
from mediamind.core.concurrency import MAX_FILE_TIMEOUT_SECONDS, TIMED_OUT, hash_timeout_for, run_with_timeout
from mediamind.core.drives import picture_readers, read_workers
from mediamind.core.reachability import mark_reachable
from mediamind.core.read_ahead import ReadAhead
from mediamind.core.faces.clustering import DEFAULT_EPS, DEFAULT_MIN_SAMPLES, cluster_embeddings
from mediamind.core.faces.engine import (
    DEFAULT_GIF_FRAMES,
    DEFAULT_MIN_FACE_SIZE,
    DEFAULT_VIDEO_FRAMES,
    MediaFaces,
    extract_file_faces,
)
from mediamind.core.hashing import hash_bytes
from mediamind.core.ingest import IN_MEMORY_MAX_BYTES, content_hash_of, lookup_file_cache, picture_facts, store_file_cache
from mediamind.core.jobs import JobContext
from mediamind.core.scanner import KIND_IMAGE, KIND_VIDEO, ScannedFile, scan_folder
from mediamind.core.video_file import why_not
from mediamind.providers.base import FaceProvider
from mediamind.store import face_writes, frame_backfill, renamed
from mediamind.store.db import open_library_db
from mediamind.store.embeddings import CachedFace, get_cached_faces, put_cached_faces
from mediamind.store.persons import FileFaces, file_ids_with_faces, persist_face_scan, upsert_file
from mediamind.store.rejected_faces import is_rejected, regions_for
from mediamind.store.unprocessed import NO_POINT, REASONS, list_unprocessed, replace_unprocessed

logger = logging.getLogger("mediamind.faces.scan")

# hash_file() has no cooperative cancellation point (a blocking read()) — on a
# stalled network/encrypted-drive mount (e.g. a Cryptomator vault gone
# unresponsive) it can hang forever with no exception to catch, freezing the
# whole scan on file #1 with no progress and no error. Mirrors dedupe.py's
# identical guard around the same hash_file() call. This is the floor
# hash_timeout_for() scales up for large files and caps at
# MAX_FILE_TIMEOUT_SECONDS so a single stalled read can't freeze the scan.
DEFAULT_HASH_TIMEOUT_SECONDS = 30.0
MAX_LEAKED_STALL_THREADS = 64

# A file that timed out in the busy first pass (many reads competing for one slow
# drive) gets one more, patient attempt at the end: read alone, with this per-file
# budget, inside an overall budget so a wedged drive cannot hold the scan for hours.
SECOND_CHANCE_TIMEOUT_SECONDS = 600.0
SECOND_CHANCE_TOTAL_BUDGET_SECONDS = 5400.0

# Hashing is I/O-bound (hash_file releases the GIL during reads), so
# oversubscribing cores pays off — mirrors dedupe.py's find_duplicates()
# identical constant/rationale (F15's hashing half; detection itself stays
# sequential, see detect_batch's docstring for why).

# Same throttle as _make_dedupe_runner's — logging every tick would flood the
# dev log on a large scan; this is just frequent enough to prove the walk is
# alive on a slow mount.
_LOG_INTERVAL_SECONDS = 2.0

# A folder with even one large video would otherwise make the user wait
# through decoding/hashing it before seeing *any* result. Videos at or above
# this size are deferred to a second pass that runs after the fast pass
# (everything else) is already hashed, detected, and persisted — so results
# are reviewable immediately and the slow videos finish in the background.
# ponytail: size is a proxy for "slow to process", not duration — good enough
# since size and video length correlate for a given codec/resolution; swap
# for an actual duration probe if this proxy turns out to be too coarse.
SLOW_VIDEO_BYTES = 200 * 1024 * 1024

# Files decoded and run through the models at once. With inference on a GPU the CPU is free
# to decode the next files meanwhile: 3 measured 4.6x faster than one at a time on 84 real
# files (Iris Xe, 2026-12-01). On the CPU alone the model already uses every core, so one.
GPU_EXTRACT_WORKERS = 3


def file_facts(scanned: ScannedFile) -> tuple[str, str | None, int, int]:
    """(content hash, picture hash or None, width, height). The picture's facts are taken while the
    file is at hand, from one read, so a later duplicate scan does not read every picture again."""
    if scanned.kind != KIND_IMAGE:
        return content_hash_of(scanned), None, 0, 0
    if scanned.size <= IN_MEMORY_MAX_BYTES:
        data = scanned.path.read_bytes()
        width, height, phash = picture_facts(data)
        return hash_bytes(data), phash, width, height
    width, height, phash = picture_facts(scanned.path)
    return content_hash_of(scanned), phash, width, height


def extract_workers(provider: FaceProvider) -> int:
    override = os.environ.get("MEDIAMIND_FACE_WORKERS")
    if override and override.isdigit():
        return max(1, int(override))
    return GPU_EXTRACT_WORKERS if getattr(provider, "device", "") == "GPU" else 1


def make_face_scan_runner(
    library_root: Path,
    provider_factory: Callable[[], FaceProvider],
    provider_id: str,
    *,
    eps: float = DEFAULT_EPS,
    pending_for_named: bool = False,
    video_frames: int = DEFAULT_VIDEO_FRAMES,
    gif_frames: int = DEFAULT_GIF_FRAMES,
    min_face_size: int = DEFAULT_MIN_FACE_SIZE,
    teach_after: Callable[[sqlite3.Connection], dict] | None = None,
    only: Callable[[Path, list[ScannedFile]], list[ScannedFile]] | None = None,
) -> Callable[[JobContext], dict]:
    """Return a face-scan runner for JobManager. `teach_after` re-sorts the
    fresh faces against the user's named examples (core/faces/teach.py).
    `only(root, files)` picks which of the files found are read."""

    def runner(ctx: JobContext) -> dict:
        started_at = time.time()
        ctx.report_progress(0, 0, "scanning")
        logger.info("Face scan: walking %s", library_root)

        # scan_folder()'s walk + per-file stat pass can take minutes on a
        # slow network/encrypted-drive mount (each file is a guarded,
        # individually-timed-out syscall — see core/scanner.py). Without
        # wiring its on_walk/on_stat callbacks through, this whole phase
        # reported nothing: the UI sat frozen on "Scanning folders" with no
        # way to tell a live-but-slow walk apart from a genuinely hung one.
        # Mirrors _make_dedupe_runner's identical wiring in api/routes/scans.py.
        last_log = 0.0

        def _throttled_log(msg: str, *args: object) -> None:
            nonlocal last_log
            now = time.monotonic()
            if now - last_log >= _LOG_INTERVAL_SECONDS:
                last_log = now
                logger.info(msg, *args)

        def on_walk(n: int) -> None:
            if ctx.cancelled():
                return
            ctx.report_progress(n, 0, "scanning", detail=f"{n} files found so far")
            _throttled_log("Face scan: %d files found so far…", n)

        def on_stat(done: int, total_walked: int) -> None:
            if ctx.cancelled():
                return
            ctx.report_progress(done, total_walked, "reading", detail=f"{done} of {total_walked} files listed")
            _throttled_log("Face scan: read details for %d/%d files…", done, total_walked)

        scanned_files = list(
            scan_folder(library_root, on_walk=on_walk, on_stat=on_stat, should_cancel=ctx.cancelled)
        )
        if ctx.cancelled():
            return {}
        if only is not None:
            scanned_files = only(library_root, scanned_files)
        with closing(open_library_db(library_root)) as known:
            scanned_files, arriving = downloading.set_apart(
                library_root, scanned_files, known, downloading.shown(ctx), ctx.cancelled)
        if ctx.cancelled():
            return {}
        total = len(scanned_files)
        logger.info("Face scan: %d files found — detecting faces", total)

        # Large videos go through a second pass (see SLOW_VIDEO_BYTES) so the
        # fast pass's results are reviewable without waiting on them.
        fast_files: list[ScannedFile] = []
        slow_files: list[ScannedFile] = []
        for f in scanned_files:
            (slow_files if f.kind == KIND_VIDEO and f.size >= SLOW_VIDEO_BYTES else fast_files).append(f)

        conn = open_library_db(library_root)
        frame_backfill.migrate(conn)  # records an older engine saved without a video frame
        provider: FaceProvider | None = None
        # Shared across both stages below: hashing (I/O) and face/video
        # extraction (decode + inference) each leak a thread on timeout, and
        # both draw from the same process-wide leaked-thread budget.
        stall_limiter = threading.Semaphore(MAX_LEAKED_STALL_THREADS)

        try:
            renamed.adopt_renamed(conn, library_root, [f for f in scanned_files if f.is_media])
            existing_file_ids = file_ids_with_faces(conn, provider_id)
            # Failed to decode twice: not tried again until the file changes. Timeouts and read
            # errors are the drive's, so those are always tried again.
            no_faces = folder_choices.no_faces_inside(library_root)  # there only copies are looked for
            broken = {u.path: u.reason for u in list_unprocessed(conn)
                      if u.reason in NO_POINT or (u.reason == "decode_failed" and u.attempts >= 2)}
            unchanged: set[int] = set()  # indexes of files known from before with this size and date

            file_ids: list[int | None] = []
            content_hashes: list[str | None] = []
            file_faces_list: list[FileFaces] = []
            no_face_files = 0
            unreadable_files = 0
            # Live counters and the current file, shown to the user as the scan runs.
            stats = {"files": total, "cached": 0, "hashed": 0, "detected": 0, "faces": 0, "no_face": 0,
                     "timed_out": 0, "unreadable": 0, "recovered": 0}
            # Every file this run could not process, by its index in file_ids:
            # (file, reason code). Kept, never dropped — see store/unprocessed.py.
            failures: dict[int, tuple[ScannedFile, str]] = {}

            def progress(done: int, total_: int, phase: str, detail: str | None = None) -> None:
                ctx.report_progress(done, total_, phase, detail=detail, stats=stats)

            def _hash_one(scanned: ScannedFile, timeout: float | None = None) -> object | None:
                """Just the I/O-bound read+hash — no DB access, so this is
                safe to run from a worker thread. Returns TIMED_OUT,
                (content hash, picture hash or None, width, height), or None (stat/hash failure)."""

                if timeout is None:
                    timeout = hash_timeout_for(scanned.size, floor=DEFAULT_HASH_TIMEOUT_SECONDS)
                try:
                    return run_with_timeout(lambda: file_facts(scanned), timeout, stall_limiter)
                except Exception as exc:
                    logger.warning("face scan: skipping %s - could not read it: %s", scanned.path, exc)
                    return None

            def hash_batch(batch: list[ScannedFile]) -> bool:
                """Hash a batch in parallel (mirrors dedupe.py's
                find_duplicates() — hash_file releases the GIL during reads,
                so oversubscribing cores pays off), then upsert the results
                serially on the single sqlite connection: sqlite3 connections
                aren't safe for concurrent access from multiple threads, so
                all DB access (both the cache lookup below and the write-back
                after hashing) stays on this thread even though the slow part
                (disk I/O) runs concurrently. Returns False if cancelled
                partway through either phase.

                An unchanged file (same size+mtime, already-cached hash) skips
                hash_file() entirely via core.ingest's persisted files cache —
                this is what makes rescanning a large library for faces cheap
                (Performance & Ingest V4 Phase 1); a changed/new file still
                goes through the stall-timeout-guarded pool exactly as before.
                """
                base = len(file_ids)
                # Cache lookups are DB reads — this thread only, before any
                # file reaches the pool (see docstring above).
                cached_by_idx: dict[int, object] = {}
                to_hash: list[int] = []
                for i, scanned in enumerate(batch):
                    cached = lookup_file_cache(conn, library_root, scanned, accept_sampled=True)
                    if cached is not None:
                        cached_by_idx[i] = cached
                    else:
                        to_hash.append(i)
                stats["cached"] += len(cached_by_idx)

                hash_results: dict[int, object] = {}
                if to_hash:
                    with ThreadPoolExecutor(read_workers(library_root)) as pool, \
                            ThreadPoolExecutor(picture_readers(library_root)) as pictures:
                        futures = {(pictures if batch[i].kind == KIND_IMAGE else pool).submit(_hash_one, batch[i]): i
                                   for i in to_hash}
                        done = 0
                        for fut in as_completed(futures):
                            hash_results[futures[fut]] = fut.result()
                            done += 1
                            stats["hashed"] += 1
                            progress(base + len(cached_by_idx) + done, total, "hashing",
                                     batch[futures[fut]].path.name)
                            if ctx.cancelled():
                                for pending in futures:
                                    pending.cancel()
                                return False
                elif cached_by_idx:
                    progress(base + len(cached_by_idx), total, "hashing")

                for i, scanned in enumerate(batch):
                    if i in cached_by_idx:
                        cached = cached_by_idx[i]
                        unchanged.add(len(file_ids))
                        file_ids.append(cached.file_id)
                        content_hashes.append(cached.content_hash)
                        continue
                    outcome = hash_results.get(i)
                    if outcome is TIMED_OUT:
                        logger.warning(
                            "face scan: skipping %s - timed out after %.0fs reading it "
                            "(likely a cloud-sync placeholder or a stalled network/encrypted-drive read)",
                            scanned.path,
                            hash_timeout_for(scanned.size, floor=DEFAULT_HASH_TIMEOUT_SECONDS),
                        )
                        stats["timed_out"] += 1
                        failures[base + i] = (scanned, "read_timeout")
                        file_ids.append(None)
                        content_hashes.append(None)
                        continue
                    if outcome is None:
                        failures[base + i] = (scanned, "read_error")
                        file_ids.append(None)
                        content_hashes.append(None)
                        continue
                    content_hash = outcome[0]  # type: ignore[index]
                    # Just read: a probe that times out while this scan keeps the drive busy must
                    # not call the folder offline.
                    mark_reachable(library_root)
                    try:
                        fid = store_file_cache(conn, library_root, scanned, *outcome)  # type: ignore[misc]
                        file_ids.append(fid)
                        content_hashes.append(content_hash)
                    except Exception:
                        failures[base + i] = (scanned, "read_error")
                        file_ids.append(None)
                        content_hashes.append(None)
                return True

            def detect_one(i: int, scanned: ScannedFile, extract_timeout: float,
                           outcome: object | None = None) -> FileFaces:
                """Faces for the file at index `i` (cache first). Updates the
                counters and the failure list; the caller stores the result.
                `outcome`: the extraction already run ahead on a worker thread."""
                nonlocal provider, no_face_files, unreadable_files
                fid = file_ids[i]
                content_hash = content_hashes[i]
                rel = scanned.path.relative_to(library_root).as_posix()

                if fid is None or content_hash is None:
                    unreadable_files += 1
                    stats["unreadable"] += 1
                    return FileFaces(file_id=fid or -1, content_hash="", decoded_ok=False, faces=[])

                if no_faces(rel):
                    return FileFaces(file_id=fid, content_hash=content_hash, decoded_ok=True, faces=[])

                cached = get_cached_faces(conn, content_hash, provider_id)
                if cached is not None:
                    regions = regions_for(conn, content_hash, provider_id)
                    kept = [cf for cf in cached if not is_rejected(regions, cf.bbox, cf.frame_no)]
                    if not kept:
                        no_face_files += 1
                        stats["no_face"] += 1
                    stats["faces"] += len(kept)
                    return FileFaces(file_id=fid, content_hash=content_hash, decoded_ok=True, faces=kept)

                if _given_up(i, rel):
                    failures[i] = (scanned, broken[rel])
                    unreadable_files += 1
                    stats["unreadable"] += 1
                    return FileFaces(file_id=fid, content_hash=content_hash, decoded_ok=False, faces=[])

                # cache miss: run provider
                if provider is None:
                    provider = provider_factory()
                    provider.prepare()

                # extract_file_faces() decodes the file (cv2.VideoCapture
                # for video has no timeout of its own — a corrupted/
                # stalled stream can retry internally for a very long
                # time) and runs inference, all with no cooperative
                # cancellation point. Same guard as hashing above, so
                # one bad video can't stall the rest of the scan.
                if outcome is None:
                    outcome = run_with_timeout(lambda: _extract(scanned), extract_timeout, stall_limiter)
                if outcome is TIMED_OUT:
                    logger.warning(
                        "face scan: skipping %s - timed out after %.0fs extracting faces "
                        "(likely a corrupted/stalled video read)",
                        scanned.path, extract_timeout,
                    )
                    stats["timed_out"] += 1
                    failures[i] = (scanned, "decode_timeout")
                    mf = MediaFaces(file=scanned, decoded_ok=False)
                else:
                    mf = outcome
                    if not mf.decoded_ok:
                        failures[i] = (scanned, why_not(scanned.path))
                face_pictures.keep_found(content_hash, mf.faces)
                cached_faces: list[CachedFace] = [
                    CachedFace(frame_no=fr.frame_no, bbox=fr.bbox, embedding=fr.embedding)
                    for fr in mf.faces
                ]
                # Only cache successful decodes — failures should be retried on the next scan.
                if mf.decoded_ok:
                    put_cached_faces(conn, content_hash, provider_id, cached_faces)
                    stats["detected"] += 1
                # update decoded_ok in the files row
                try:
                    # size/mtime as listed (a fresh stat is another round trip on a network drive)
                    upsert_file(conn, rel, scanned.kind, scanned.size, scanned.mtime, content_hash, mf.decoded_ok)
                except Exception:
                    pass
                conn.commit()

                regions = regions_for(conn, content_hash, provider_id)
                kept = [cf for cf in cached_faces if not is_rejected(regions, cf.bbox, cf.frame_no)]
                stats["faces"] += len(kept)
                if not mf.decoded_ok:
                    unreadable_files += 1
                    stats["unreadable"] += 1
                elif not kept:
                    no_face_files += 1
                    stats["no_face"] += 1
                return FileFaces(file_id=fid, content_hash=content_hash, decoded_ok=mf.decoded_ok, faces=kept)

            reads: ReadAhead | None = None

            def _extract(scanned: ScannedFile) -> MediaFaces:
                ready = reads  # a read that timed out may still be here when the batch is over
                return extract_file_faces(
                    scanned, provider, data=ready.take(scanned) if ready is not None else None,
                    video_frames=video_frames,
                    gif_frames=gif_frames,
                    min_face_size=min_face_size,
                )

            def _given_up(i: int, rel: str) -> bool:
                return i in unchanged and rel in broken

            def _needs_extract(i: int, scanned: ScannedFile) -> bool:
                rel = scanned.path.relative_to(library_root).as_posix()
                return (file_ids[i] is not None and content_hashes[i] is not None and not no_faces(rel)
                        and get_cached_faces(conn, content_hashes[i], provider_id) is None
                        and not _given_up(i, rel))

            def detect_batch(batch: list[ScannedFile], start_offset: int) -> bool:
                """Detect faces (cache-first) for one batch, appending to
                file_faces_list. `start_offset` locates the batch's entries in
                file_ids/content_hashes. Returns False if cancelled partway through.

                Files not in the cache are decoded and run through the models a few
                at a time on worker threads (when the provider runs on a GPU), ahead
                of this thread; every database read and write stays here, in file order."""
                nonlocal provider, reads
                misses = [j for j in range(len(batch)) if _needs_extract(start_offset + j, batch[j])]
                if misses and provider is None:
                    provider = provider_factory()
                    provider.prepare()
                # Decoding reads the file too: never more at once than the drive takes.
                workers = min(extract_workers(provider), read_workers(library_root)) if misses else 1
                pool = ThreadPoolExecutor(max_workers=workers) if workers > 1 else None
                ahead: dict[int, Future] = {}
                queue = iter(misses)

                reads = ReadAhead([batch[j] for j in misses], picture_readers(library_root), stall_limiter) if misses else None

                def fill() -> None:
                    if reads is not None:
                        reads.fill()
                    while pool is not None and len(ahead) < workers * 2:
                        j = next(queue, None)
                        if j is None:
                            return
                        ahead[j] = pool.submit(run_with_timeout, lambda sc=batch[j]: _extract(sc),
                                               MAX_FILE_TIMEOUT_SECONDS, stall_limiter)

                started = time.monotonic()
                try:
                    fill()
                    for local_i, scanned in enumerate(batch):
                        if ctx.cancelled():
                            return False
                        progress(len(file_faces_list), total, "detecting", scanned.path.name)
                        future = ahead.pop(local_i, None)
                        outcome = None
                        if future is not None:
                            try:
                                outcome = future.result()
                            except Exception:
                                outcome = None  # detect_one runs it again on this thread
                        fill()
                        file_faces_list.append(detect_one(start_offset + local_i, scanned,
                                                          MAX_FILE_TIMEOUT_SECONDS, outcome))
                        progress(len(file_faces_list), total, "detecting", scanned.path.name)
                    if misses:
                        took = time.monotonic() - started
                        logger.info("Face scan: looked for faces in %d files in %.0fs (%.2f files/s) on %s, %d at a time",
                                    len(misses), took, len(misses) / max(took, 1e-6),
                                    getattr(provider, "device", "cpu"), workers)
                    return True
                finally:
                    if pool is not None:
                        pool.shutdown(wait=False, cancel_futures=True)
                    if reads is not None:
                        reads.close()
                        reads = None

            def second_chance() -> bool:
                """One patient, one-at-a-time retry of the files that only timed
                out (drive too slow while many reads competed). Returns False if
                cancelled."""
                retry = [(i, sc) for i, (sc, code) in sorted(failures.items())
                         if code in ("read_timeout", "decode_timeout")]
                started = time.monotonic()
                for n, (i, scanned) in enumerate(retry):
                    if ctx.cancelled():
                        return False
                    if time.monotonic() - started > SECOND_CHANCE_TOTAL_BUDGET_SECONDS:
                        logger.warning("face scan: second-chance time budget used up; %d files stay unprocessed",
                                       len(retry) - n)
                        break
                    progress(n, len(retry), "retrying", scanned.path.name)
                    if file_ids[i] is None or content_hashes[i] is None:
                        outcome = _hash_one(scanned, SECOND_CHANCE_TIMEOUT_SECONDS)
                        if outcome is None:
                            failures[i] = (scanned, "read_error")
                        if outcome is TIMED_OUT or outcome is None:
                            continue  # still unreadable — stays in the unprocessed list
                        try:
                            file_ids[i] = store_file_cache(conn, library_root, scanned, *outcome)  # type: ignore[misc]
                            content_hashes[i] = outcome[0]  # type: ignore[index]
                        except Exception:
                            continue
                    del failures[i]
                    nonlocal_unreadable_undo()
                    file_faces_list[i] = detect_one(i, scanned, SECOND_CHANCE_TIMEOUT_SECONDS)
                    if i not in failures:
                        stats["recovered"] += 1
                return True

            def nonlocal_unreadable_undo() -> None:
                """A retried file was counted unreadable by its first attempt;
                detect_one() counts it again only if it fails again."""
                nonlocal unreadable_files
                unreadable_files -= 1
                stats["unreadable"] -= 1

            def cluster_and_persist(files_done: int) -> dict:
                """Cluster whatever's in file_faces_list so far and persist it.
                Safe to call more than once — persist_face_scan() fully rebuilds
                the provider's faces/persons rows each time it's called."""
                flat_embeddings: list[np.ndarray] = []
                flat_owners: list[int] = []
                for media_idx, ff in enumerate(file_faces_list):
                    for cf in ff.faces:
                        flat_embeddings.append(cf.embedding)
                        flat_owners.append(media_idx)

                flat_labels = cluster_embeddings(
                    flat_embeddings, eps=eps, min_samples=DEFAULT_MIN_SAMPLES
                )
                n_people = len({int(l) for l in flat_labels if int(l) != -1})

                new_file_ids = {
                    ff.file_id
                    for ff in file_faces_list
                    if ff.file_id >= 0 and ff.file_id not in existing_file_ids
                }

                summary = {
                    "files": files_done,
                    "faces": len(flat_embeddings),
                    "people": n_people,
                    "no_face_files": no_face_files,
                    "unreadable_files": unreadable_files,
                }

                return persist_face_scan(
                    conn,
                    scan_id=ctx.job_id,
                    provider_id=provider_id,
                    file_faces=file_faces_list,
                    labels=flat_labels,
                    owners=flat_owners,
                    started_at=started_at,
                    finished_at=time.time(),
                    params={
                        "type": "faces",
                        "provider_id": provider_id,
                        "eps": eps,
                        "video_frames": video_frames,
                        "gif_frames": gif_frames,
                    },
                    summary=summary,
                    pending_for_named=pending_for_named,
                    new_file_ids=new_file_ids,
                )

            # Pass 1: everything except large videos — hashed, detected, and
            # persisted first so results are reviewable right away.
            if not hash_batch(fast_files):
                return {}
            if not detect_batch(fast_files, 0):
                return {}

            if slow_files and fast_files:
                ctx.report_progress(0, 0, "clustering")
                cluster_and_persist(len(fast_files))
                # Tells the frontend to refetch persons now — pass 2 below
                # keeps running in the background while the user reviews.
                ctx.report_progress(len(file_faces_list), total, "reviewable")

                if not hash_batch(slow_files):
                    return {}
                if not detect_batch(slow_files, len(fast_files)):
                    return {}

            if not second_chance():
                return {}

            if ctx.cancelled():
                return {}

            # Keep every file that could not be processed, with the reason, so the
            # user can see it in the folder view and label it by hand.
            try:
                replace_unprocessed(
                    conn,
                    [
                        (sc.path.relative_to(library_root).as_posix(), sc.kind, sc.size, code, REASONS[code])
                        for sc, code in failures.values()
                    ],
                    ctx.job_id,
                )
            except Exception:
                logger.exception("face scan: could not record the unprocessed files")

            # Prune stale faces for paths no longer on disk (external moves/
            # deletes) — done once, after both passes, using every file seen
            # this run. Pruning after only the fast pass would wrongly treat a
            # not-yet-reached slow video's existing faces as stale.
            seen_file_ids = {fid for fid in file_ids if fid is not None}
            if seen_file_ids:
                # Only files with no face left are pruned, so a directory that merely timed out
                # this walk never loses a real person's identity data (see scan_folder's timeout).
                face_writes.prune_unseen(conn, provider_id, seen_file_ids)
                conn.commit()

            ctx.report_progress(0, 0, "clustering")
            ctx.report_progress(0, 0, "saving")
            final_summary = cluster_and_persist(total)
            final_summary["arriving"] = len(arriving)
            if teach_after is not None:
                ctx.report_progress(0, 0, "sorting")
                try:
                    final_summary["teaching"] = teach_after(conn)
                except Exception:
                    logger.exception("Face scan: sorting by named examples failed")

        finally:
            conn.close()

        return final_summary

    return runner
