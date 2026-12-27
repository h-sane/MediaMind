"""Shared per-file ingest pipeline: index + hash-cache, incremental dedupe
flagging, immediate face matching, thumbnail pre-warm.

`ingest_file` (and its convenience wrapper `ingest_path`) is the one place
that knows how to fully process a single file. The always-on watcher/worker
(a separate, parallel effort — see docs/PERFORMANCE_AND_INGEST_V4_PLAN.md
Phase 2) calls `ingest_path` once per changed file. The two existing
full-folder scans (`core.dedupe.find_duplicates`, `core.faces.scan`) source
their per-file hash/phash caching through this module's `lookup_file_cache`/
`store_file_cache` (the split, thread-pool-safe halves of the same cache —
see the docstring on `hash_and_cache_file` for why they're split) instead of
re-implementing it, while keeping their own walk and finalize step (union-find
for dedupe, DBSCAN for faces) intact — this is one shared per-file body, not a
shared framework.

Ingest never moves or deletes a file. It only writes index rows (`files`,
`embeddings`, `faces`, `pending_matches`, `duplicate_flags`) and warms the
thumbnail cache — CLAUDE.md's "never break user media" / "review before
commit" rules apply to every write here (see `_match_faces_to_existing_persons`
for how the confidence-based review gate is preserved).
"""

from __future__ import annotations

import io
import logging
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from mediamind.core import face_pictures, folder_choices, foreground
from mediamind.core.faces.engine import extract_file_faces
from mediamind.core.hashing import EMPTY_HASH, identity_hash, is_sampled
from mediamind.core.loaders import register_heif
from mediamind.core.scanner import KIND_GIF, KIND_IMAGE, KIND_VIDEO, ScannedFile, kind_of
from mediamind.core.thumbnails import media_thumbnail_jpeg
from mediamind.core.video_file import why_not
from mediamind.providers.base import FaceProvider
from mediamind.store.fingerprints import tells_apart
from mediamind.store.file_lookup import file_row_for, same_date
from mediamind.store import face_assignments, face_writes, fingerprints
from mediamind.store.duplicate_flags import flag_duplicate
from mediamind.store.db import when_free
from mediamind.store.embeddings import CachedFace, get_cached_faces, put_cached_faces
from mediamind.store.persons import (
    SUGGEST_MATCH_THRESHOLD,
    gate_face_match,
    load_person_centroids,
    upsert_file,
)
from mediamind.store import rejected_matches
from mediamind.store.rejected_faces import is_rejected, regions_for
from mediamind.store.unprocessed import forget_unprocessed, note_unprocessed

logger = logging.getLogger("mediamind.ingest")
_SLOW_FILE_SECONDS = 10.0
_FLAG_LOCK = threading.Lock()


def _flagged_by(conn: sqlite3.Connection, path: str, match_path: str) -> bool:
    return conn.execute("SELECT 1 FROM duplicate_flags WHERE path = ? AND match_path = ?",
                        (path, match_path)).fetchone() is not None

# Matches api/routes/fs.py's /thumbnail route default `size` query param —
# the grid tile size the Explorer/Gallery view actually requests, so a
# pre-warmed cache entry is the one a folder-open request will hit.
DEFAULT_GRID_THUMB_SIZE = 256

# Mirrors core.dedupe.DEFAULT_NEAR_THRESHOLD. Duplicated (not imported) to
# keep this module dependency-free of core.dedupe — dedupe.py imports the
# hash-cache helpers below, and a back-import here would create a cycle.
_NEAR_THRESHOLD = 5


# ---------------------------------------------------------------------------
# Step 1: hash + phash cache (shared by ingest_file, core.dedupe, core.faces.scan)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _HashCache:
    file_id: int
    content_hash: str
    phash: str | None
    was_cached: bool = False
    width: int | None = None
    height: int | None = None


# A picture up to this size is read once into memory and hashed and measured from there.
IN_MEMORY_MAX_BYTES = 64 * 1024 * 1024


def picture_facts(source: Path | bytes) -> tuple[int, int, str | None]:
    """(width, height, perceptual hash) of a picture. A picture that cannot be decoded gets "", which
    is stored so it is not read again; None means the read failed and is worth another try."""
    try:
        import imagehash
        from PIL import Image

        register_heif()
        with Image.open(io.BytesIO(source) if isinstance(source, bytes) else str(source)) as im:
            width, height = im.size
            return width, height, str(imagehash.phash(im))
    except Exception as exc:
        return 0, 0, None if getattr(exc, "errno", None) else ""


def picture_hash(path: Path) -> str | None:
    """Perceptual hash as a hex string, or None if the picture cannot be read."""
    return picture_facts(path)[2] or None


def _hex_to_imagehash(hex_str: str):
    try:
        import imagehash

        return imagehash.hex_to_hash(hex_str)
    except Exception:
        return None


def lookup_file_cache(
    conn: sqlite3.Connection, library_root: Path, scanned: ScannedFile, *, accept_sampled: bool = False
) -> _HashCache | None:
    """DB-read-only cache check: unchanged size+mtime and a real stored
    content_hash (and, for images, a stored phash) means the file's bytes
    haven't changed since it was last hashed — safe to reuse without
    re-reading it. Returns None on a cache miss (new/changed file, or never
    seen before).

    Read-only, so this is safe to call from any thread — but only the one
    thread that owns `conn` for the duration (sqlite3 connections cannot be
    shared across threads). Callers that hash in parallel across a
    ThreadPoolExecutor (core.dedupe.find_duplicates, core.faces.scan) must
    call this only on the thread that opened `conn`, before handing files to
    the pool — see those modules for the split lookup/hash/store pattern.
    """
    rel = scanned.path.relative_to(library_root).as_posix()
    row = file_row_for(conn, rel, "id, size, mtime, content_hash, phash, full_hash, width, height")
    if row is None or row["size"] != scanned.size or not same_date(row["mtime"], scanned.mtime):
        return None
    content_hash = row["content_hash"]
    # A sampled fingerprint (big videos, face scan only) is not proof of identical bytes, so a
    # caller that treats equal hashes as exact duplicates gets the full one, or reads the file.
    if is_sampled(content_hash) and not accept_sampled:
        content_hash = row["full_hash"]
    if not content_hash or (scanned.kind == KIND_IMAGE and row["phash"] is None):
        return None
    return _HashCache(file_id=row["id"], content_hash=content_hash, phash=row["phash"], was_cached=True,
                      width=row["width"], height=row["height"])


def store_file_cache(
    conn: sqlite3.Connection,
    library_root: Path,
    scanned: ScannedFile,
    content_hash: str,
    phash: str | None,
    width: int | None = None,
    height: int | None = None,
) -> int:
    """DB-write-only: upsert the files row with a freshly computed hash/phash.
    Same single-thread-owns-`conn` constraint as `lookup_file_cache` — callers
    that hashed in a pool must call this back on the connection's own thread."""
    rel = scanned.path.relative_to(library_root).as_posix()
    # An unchanged file keeps the kind of hash it has: names, Nos and found faces are filed
    # under it. A full hash read for a file filed under a sampled one is kept beside it.
    full_hash = None
    row = file_row_for(conn, rel, "size, mtime, content_hash")
    if (row is not None and row["content_hash"] and row["size"] == scanned.size and same_date(row["mtime"], scanned.mtime)
            and is_sampled(row["content_hash"]) != is_sampled(content_hash)):
        if not is_sampled(content_hash):
            full_hash = content_hash
        content_hash = row["content_hash"]
    file_id = upsert_file(conn, rel, scanned.kind, scanned.size, scanned.mtime, content_hash, None, phash=phash,
                          full_hash=full_hash, width=width or None, height=height or None)
    conn.commit()
    fingerprints.note(library_root, library_root / rel, content_hash, scanned.size, phash or None)
    return file_id


def content_hash_of(scanned: ScannedFile, pause=None) -> str:
    return identity_hash(scanned.path, scanned.size, scanned.kind == KIND_VIDEO,
                         lambda: fingerprints.has_full_hash(scanned.size), pause)


def hash_and_cache_file(conn: sqlite3.Connection, library_root: Path, scanned: ScannedFile) -> _HashCache:
    """Look up the cache and, on a miss, hash + store — one call.

    Only safe for single-file, single-threaded callers (e.g. `ingest_file`,
    invoked once per file by the always-on worker's one thread — see Phase 2).
    NOT safe to call concurrently from a thread pool sharing one connection;
    multi-threaded callers must use `lookup_file_cache`/`store_file_cache`
    directly, split across the pool boundary (see core.dedupe.find_duplicates
    for the pattern).
    """
    cached = lookup_file_cache(conn, library_root, scanned, accept_sampled=True)
    if cached is not None:
        return cached
    # New files are read behind whatever the user is waiting for, on a drive both may share.
    content_hash = content_hash_of(scanned, lambda: foreground.wait_for_pages(0.1))
    width, height, phash = picture_facts(scanned.path) if scanned.kind == KIND_IMAGE else (0, 0, None)
    file_id = when_free(conn, lambda: store_file_cache(conn, library_root, scanned, content_hash, phash, width, height))
    return _HashCache(file_id=file_id, content_hash=content_hash, phash=phash, was_cached=False)


# ---------------------------------------------------------------------------
# Step 2 (Phase 3): cheap existing-duplicate lookup
# ---------------------------------------------------------------------------


class _PhashIndex:
    """Each folder's picture hashes as one numpy array, so a new picture is compared with all of
    them at once: a Python loop over every row cost about 30 µs a row, under the lock every new
    file takes (about 3 s a file in a folder of 100,000 pictures). Rows added since the last look
    are read by id; a hit is checked against the index before it counts, so a row deleted or
    changed since is never reported."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_folder: dict[str, tuple[int, np.ndarray, np.ndarray]] = {}  # last id, ids, hashes

    def nearest(self, conn: sqlite3.Connection, folder: str, target: int, limit: int) -> list[int]:
        """Row ids whose hash is within `limit` bits of `target`, nearest first."""
        with self._lock:
            last, ids, bits = self._by_folder.get(folder, (0, np.empty(0, np.int64), np.empty(0, np.uint64)))
            top = conn.execute("SELECT MAX(id) FROM files").fetchone()[0] or 0
            if top < last:  # the folder's index was made again: read it again
                last, ids, bits = 0, np.empty(0, np.int64), np.empty(0, np.uint64)
            rows = conn.execute("SELECT id, phash FROM files WHERE id > ? AND phash IS NOT NULL", (last,)).fetchall()
            new = [(r[0], int(r[1], 16)) for r in rows if r[1] and len(r[1]) == 16 and _is_hex(r[1])]
            if rows:
                last = max(last, max(r[0] for r in rows))
            if new:
                ids = np.concatenate([ids, np.array([i for i, _ in new], np.int64)])
                bits = np.concatenate([bits, np.array([b for _, b in new], np.uint64)])
            self._by_folder[folder] = (last, ids, bits)
        if not len(ids):
            return []
        dist = fingerprints.hamming(bits, target)
        close = np.nonzero(dist <= limit)[0]
        return [int(ids[i]) for i in close[np.argsort(dist[close], kind="stable")]]

    def forget(self) -> None:
        with self._lock:
            self._by_folder.clear()


def _is_hex(text: str) -> bool:
    try:
        int(text, 16)
        return True
    except ValueError:
        return False


_PHASHES = _PhashIndex()


def _find_existing_match(
    conn: sqlite3.Connection,
    rel: str,
    content_hash: str,
    phash: str | None,
    kind: str,
    folder: str = "",
) -> tuple[str | None, str | None]:
    """Return (match_path, match_type) for an existing `files` row this file
    duplicates, or (None, None). Exact matching covers every media kind
    (mirrors core.dedupe's docstring); near (phash Hamming distance) is
    images only, against all of the folder's pictures at once (_PhashIndex).
    `folder`: which folder's index this is (its root), the key of the cached hashes.
    """
    if content_hash == EMPTY_HASH:
        return None, None
    row = conn.execute(
        "SELECT path FROM files WHERE content_hash = ? AND path != ? LIMIT 1",
        (content_hash, rel),
    ).fetchone()
    if row is not None:
        return row["path"], "exact"

    if kind == KIND_IMAGE and phash and len(phash) == 16 and _is_hex(phash) and tells_apart(phash):
        for file_id in _PHASHES.nearest(conn, folder, int(phash, 16), _NEAR_THRESHOLD):
            r = conn.execute("SELECT path, phash FROM files WHERE id = ?", (file_id,)).fetchone()
            if r is None or r["path"] == rel or not r["phash"] or len(r["phash"]) != 16 or not _is_hex(r["phash"]):
                continue
            if bin(int(r["phash"], 16) ^ int(phash, 16)).count("1") <= _NEAR_THRESHOLD:
                return r["path"], "near"
    return None, None


# ---------------------------------------------------------------------------
# Step 3 (Phase 4): immediate match-to-existing-person (no DBSCAN)
# ---------------------------------------------------------------------------


def _best_person(embedding: np.ndarray, persons: dict[int, np.ndarray]) -> tuple[int | None, float]:
    """argmax cosine similarity against every existing person centroid,
    clearing SUGGEST_MATCH_THRESHOLD — the floor worth reporting at all;
    `gate_face_match` (store/persons.py) decides auto-attach vs. pending vs.
    drop from there. Mirrors persist_face_scan's per-cluster matching,
    applied per-face instead of per-cluster."""
    best_pid: int | None = None
    best_sim = SUGGEST_MATCH_THRESHOLD
    for pid, centroid in persons.items():
        sim = float(np.dot(embedding, centroid))
        if sim > best_sim:
            best_sim = sim
            best_pid = pid
    return best_pid, best_sim


def _was_rejected(conn: sqlite3.Connection, content_hash: str, frame_no: int, person_id: int) -> bool:
    """Same rejected-pairs check persist_face_scan does before re-staging a
    pending match — a user's "not this person" must survive here too."""
    row = conn.execute(
        """
        SELECT 1
        FROM pending_matches pm
        JOIN faces f ON f.id = pm.face_id
        JOIN files fi ON fi.id = f.file_id
        WHERE pm.decision = 'rejected' AND fi.content_hash = ? AND f.frame_no = ? AND pm.person_id = ?
        LIMIT 1
        """,
        (content_hash, frame_no, person_id),
    ).fetchone()
    return row is not None


def _match_faces_to_existing_persons(
    conn: sqlite3.Connection,
    file_id: int,
    content_hash: str,
    faces: list[CachedFace],
    provider_id: str,
) -> tuple[int, int]:
    """Match each of this file's faces against existing person centroids —
    no DBSCAN (that stays a whole-library batch operation; see
    core.faces.scan's cluster_and_persist). A face matching nobody is stored
    with person_id=NULL and picked up by the next full scan's DBSCAN pass.

    Guarded to run only the first time a file gets faces rows for this
    provider (`file_ids_with_faces`-style check): a file that already has
    faces rows was already handled either by this path or by a full scan's
    persist_face_scan, and re-running here would either duplicate its faces
    rows or silently blow away an already-decided pending_matches row (which
    persist_face_scan's wipe-and-rebuild is careful to preserve via its
    rejected-pairs snapshot — a single-file path isn't set up to replicate
    that machinery, so it simply defers a content change on an
    already-scanned file to the next full scan instead, the documented
    incremental-path backstop).

    Returns (new_faces, pending_faces).
    """
    if not faces:
        return 0, 0
    already_done = conn.execute(
        "SELECT 1 FROM faces WHERE file_id = ? AND provider_id = ? LIMIT 1",
        (file_id, provider_id),
    ).fetchone()
    if already_done is not None:
        return 0, 0

    persons = load_person_centroids(conn, provider_id)
    # A face the user (or an earlier sort) already put on someone keeps them, wherever the file
    # was when that was decided (core/reindex.py carries these along with a moved file).
    known = face_assignments.assignments_for(conn, content_hash, provider_id)
    said_no = rejected_matches.load(conn, provider_id)

    new_faces = 0
    pending_faces = 0
    for f in faces:
        a = face_assignments.find_assignment(known, f.bbox, f.frame_no)
        if a is not None:
            face_writes.add_face(conn, file_id, provider_id, f.frame_no, f.bbox,
                                 np.asarray(f.embedding, dtype=np.float32).tobytes(), a.person_id, 1.0)
            new_faces += 1
            continue
        pid, sim = _best_person(f.embedding, persons)
        was_rejected = pid is not None and (
            _was_rejected(conn, content_hash, f.frame_no, pid)
            or rejected_matches.is_rejected(said_no, content_hash, f.bbox, pid, f.frame_no))
        decision = gate_face_match(pid, sim, pending_enabled=True, was_rejected=was_rejected)

        embedding_blob = np.asarray(f.embedding, dtype=np.float32).tobytes()
        face_id = face_writes.add_face(conn, file_id, provider_id, f.frame_no, f.bbox, embedding_blob,
                                       decision.person_id, sim if pid is not None else 0.0)
        new_faces += 1

        if decision.pending_person_id is not None:
            pending_faces += face_writes.add_pending_match(conn, face_id, decision.pending_person_id, sim)
        elif decision.record_assignment and decision.person_id is not None:
            face_assignments.record_assignment(
                conn, content_hash, provider_id, f.bbox, decision.person_id, source="cluster", frame_no=f.frame_no,
            )

    conn.commit()
    return new_faces, pending_faces


def _detect_and_cache(
    conn: sqlite3.Connection,
    scanned: ScannedFile,
    rel: str,
    content_hash: str,
    provider: FaceProvider,
    provider_id: str,
) -> list[CachedFace]:
    """Cache-miss path: run the provider once, persist to the embeddings
    cache, update decoded_ok. Mirrors core.faces.scan's detect_batch
    cache-miss branch (that branch stays as its own inline implementation
    there — it's already routed through this same shared embeddings.py
    cache, and needs its own FileFaces/counter bookkeeping for the batch
    clustering handoff, so extracting a further-shared function buys little)."""
    provider.prepare()
    mf = extract_file_faces(scanned, provider)
    face_pictures.keep_found(content_hash, mf.faces)
    cached_faces = [
        CachedFace(frame_no=fr.frame_no, bbox=fr.bbox, embedding=fr.embedding) for fr in mf.faces
    ]
    if mf.decoded_ok:
        when_free(conn, lambda: put_cached_faces(conn, content_hash, provider_id, cached_faces))
        forget_unprocessed(conn, rel)
    else:
        note_unprocessed(conn, rel, scanned.kind, scanned.size, why_not(scanned.path))
    try:
        upsert_file(conn, rel, scanned.kind, scanned.size, scanned.mtime, content_hash, mf.decoded_ok)
        conn.commit()
    except Exception:
        pass

    regions = regions_for(conn, content_hash, provider_id)
    return [cf for cf in cached_faces if not is_rejected(regions, cf.bbox, cf.frame_no)]


# ---------------------------------------------------------------------------
# The shared per-file pipeline
# ---------------------------------------------------------------------------


@dataclass
class IngestOutcome:
    file_id: int | None
    content_hash: str | None
    was_cached: bool          # skipped hashing (unchanged file)
    duplicate_of: str | None  # rel-path of an existing matching file, if any
    match_type: str | None    # "exact" | "near"
    new_faces: int
    pending_faces: int        # staged into pending_matches (named-person gate)


_EMPTY_OUTCOME = IngestOutcome(
    file_id=None, content_hash=None, was_cached=False,
    duplicate_of=None, match_type=None, new_faces=0, pending_faces=0,
)


def ingest_file(
    conn: sqlite3.Connection,
    library_root: Path,
    scanned: ScannedFile,
    *,
    provider: FaceProvider | None = None,
    provider_id: str | None = None,
    warm_thumbnail: bool = True,
) -> IngestOutcome:
    """Index, hash (cached), dedupe-check, face-match, and thumbnail-warm one
    file. Never raises — one bad file must never crash a batch (per-step
    fault isolation, matching the project's existing scan pattern).

    Writes only DB index rows and the thumbnail cache; never touches the
    file itself.
    """
    # A video is announced before it is read: one that stalls is then named in the log.
    video = scanned.kind == KIND_VIDEO
    if video:
        logger.info("ingest: video %s (%.2f GB)", scanned.path.name, scanned.size / 1e9)
    started = time.perf_counter()
    try:
        cache = hash_and_cache_file(conn, library_root, scanned)
    except Exception:
        logger.warning("ingest: failed to hash %s", scanned.path, exc_info=True)
        return _EMPTY_OUTCOME

    rel = scanned.path.relative_to(library_root).as_posix()

    duplicate_of: str | None = None
    match_type: str | None = None
    if scanned.is_media:
        try:
            with _FLAG_LOCK:  # two copies read at once must not each be flagged as the other's
                duplicate_of, match_type = _find_existing_match(
                    conn, rel, cache.content_hash, cache.phash, scanned.kind, str(library_root)
                )
                if duplicate_of and not _flagged_by(conn, duplicate_of, rel):
                    flag_duplicate(conn, rel, duplicate_of, match_type, cache.content_hash)
        except Exception:
            logger.warning("ingest: dedupe check failed for %s", scanned.path, exc_info=True)

    hashed = time.perf_counter()
    new_faces = pending_faces = 0
    if (provider_id and scanned.kind in (KIND_IMAGE, KIND_GIF, KIND_VIDEO)
            and folder_choices.duplicates_only_at(scanned.path) is None):
        try:
            faces = get_cached_faces(conn, cache.content_hash, provider_id)
            if faces is None:
                if provider is None:
                    faces = []
                else:
                    faces = _detect_and_cache(conn, scanned, rel, cache.content_hash, provider, provider_id)
            elif faces:
                # Faces ignored before (one by one, or the whole file) stay ignored, as on a scan.
                regions = regions_for(conn, cache.content_hash, provider_id)
                faces = [cf for cf in faces if not is_rejected(regions, cf.bbox, cf.frame_no)]
            if faces:
                new_faces, pending_faces = when_free(conn, lambda: _match_faces_to_existing_persons(
                    conn, cache.file_id, cache.content_hash, faces, provider_id
                ))
        except Exception:
            conn.rollback()  # a file or person removed while it was read: keep none of its faces
            logger.warning("ingest: face step failed for %s", scanned.path, exc_info=True)
            try:  # listed as not scanned, and tried again by itself (core/faces/rescan.py)
                note_unprocessed(conn, rel, scanned.kind, scanned.size, "interrupted")
            except sqlite3.Error:
                conn.rollback()
                logger.warning("ingest: could not note it as not scanned either", exc_info=True)

    faced = time.perf_counter()
    if warm_thumbnail and scanned.kind in (KIND_IMAGE, KIND_GIF, KIND_VIDEO):
        try:
            media_thumbnail_jpeg(scanned.path, scanned.kind, DEFAULT_GRID_THUMB_SIZE,
                                 content_hash=cache.content_hash)
        except Exception:
            logger.warning("ingest: thumbnail warm failed for %s", scanned.path, exc_info=True)

    done = time.perf_counter()
    if video or done - started > _SLOW_FILE_SECONDS:
        logger.info("ingest: %s done in %.1f s (fingerprint %.1f, faces %.1f, thumbnail %.1f)", scanned.path.name,
                    done - started, hashed - started, faced - hashed, done - faced)
    return IngestOutcome(
        file_id=cache.file_id,
        content_hash=cache.content_hash,
        was_cached=cache.was_cached,
        duplicate_of=duplicate_of,
        match_type=match_type,
        new_faces=new_faces,
        pending_faces=pending_faces,
    )


def ingest_path(
    conn: sqlite3.Connection,
    library_root: Path,
    abs_path: Path,
    *,
    provider: FaceProvider | None = None,
    provider_id: str | None = None,
    warm_thumbnail: bool = True,
) -> IngestOutcome:
    """Stat a single absolute path into a ScannedFile and ingest it.

    Entry point for external callers (the always-on watcher/worker) — they
    never construct ScannedFile themselves. FROZEN SIGNATURE: a parallel
    effort (core/ingest_worker.py) calls this exact signature — do not change it.
    """
    abs_path = Path(abs_path)
    try:
        stat = abs_path.stat()
    except OSError:
        return _EMPTY_OUTCOME
    scanned = ScannedFile(path=abs_path, kind=kind_of(abs_path), size=stat.st_size, mtime=stat.st_mtime)
    return ingest_file(
        conn, library_root, scanned,
        provider=provider, provider_id=provider_id, warm_thumbnail=warm_thumbnail,
    )
