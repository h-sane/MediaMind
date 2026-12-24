"""Duplicate detection: exact (content hash) + near (perceptual hash).

Detection is read-only. Exact matching covers every media kind; look-alikes are matched by
perceptual hash for pictures and by core/video_signature.py for videos. Two videos that carry the
same video data and differ only in the header (the creation date) count as exact.
Groups are built with union-find so a file connected by either signal joins
the same group.

Known behavior: perceptually uniform images (e.g. solid colors) hash alike
and will group as near-duplicates â€” they are visually identical, and the
user always reviews before anything is removed.
"""

from __future__ import annotations

import hashlib
import itertools
import logging
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

from mediamind.core.concurrency import TIMED_OUT, hash_timeout_for, run_with_timeout
from mediamind.store.fingerprints import tells_apart
from mediamind.core.drives import picture_readers, read_workers
from mediamind.core.hashing import EMPTY_HASH, hash_bytes, hash_file
from mediamind.core.ingest import IN_MEMORY_MAX_BYTES, _hex_to_imagehash, lookup_file_cache, picture_facts, store_file_cache
from mediamind.core import keeper, video_signature
from mediamind.core.loaders import register_heif
from mediamind.core.scanner import KIND_IMAGE, KIND_VIDEO, ScannedFile
from mediamind.core.video_file import why_not
from mediamind.store import renamed
from mediamind.store.duplicates import (cached_tails, cached_video_signature, load_scan, set_match, store_tails,
                                        store_video_signatures)

logger = logging.getLogger("mediamind.dedupe")

DEFAULT_NEAR_THRESHOLD = 5  # max pHash hamming distance to call two images "near"

# A single stalled read must never freeze the whole scan: nothing else bounds
# one file's I/O time. Seen in practice with cloud-sync placeholder files
# (OneDrive Files-On-Demand, Google Drive streaming) and stalled
# network/encrypted-drive mounts, where a single `open()`/`read()` can block
# indefinitely. This is the floor hash_timeout_for() scales up for large files
# (so a big-but-healthy video isn't skipped just for being big) and caps at
# MAX_FILE_TIMEOUT_SECONDS (so a single stalled read can't freeze the scan).
DEFAULT_FILE_TIMEOUT_SECONDS = 30.0

# Mirrors scanner.MAX_LEAKED_STALL_THREADS: a file whose read times out
# leaks its watchdog thread forever, so a chronically wedged mount can leak
# one thread per stalled file with no bound across a large library â€” this
# caps how many of those a single find_duplicates() call will tolerate
# before failing further stalls fast instead of adding to the pile.
MAX_LEAKED_STALL_THREADS = 64

# Hashing is I/O-bound (hash_file releases the GIL during reads; Pillow's
# decode is mostly C), so concurrent reads keep the disk's queue busy â€” as many
# as the drive takes (core/drives.read_workers), never one count for every drive.
def _workers(files: list) -> int:
    return read_workers(files[0].path) if files else 1

# A file this big is logged when it is read in full, so a long quiet stretch in a
# scan's log can be told apart from a hang.
_LOG_BIG_FILE_BYTES = 512 * 1024 * 1024


@dataclass
class DuplicateFile:
    path: Path
    size: int
    mtime: float
    kind: str
    content_hash: str
    width: int = 0
    height: int = 0
    is_best: bool = False
    duration: float = 0.0  # seconds, videos only
    # Stable across scans (unlike content_hash, which falls back to a
    # per-scan positional sentinel for unique-size files) â€” set once a file's
    # final group is known, see find_duplicates(). Used to build a
    # cross-scan group_signature() for the dismissal feature.
    identity: str = ""

    @property
    def pixels(self) -> int:
        return self.width * self.height


@dataclass
class DuplicateGroup:
    files: list[DuplicateFile]
    match: str  # "exact" | "near" | "longer" (videos of other lengths, one continuing another)


def group_signature(identities: list[str]) -> str:
    """A stable cross-scan fingerprint for a group's exact member set.

    Sorted-multiset (not a set) so a 2-file dismissed group and a 3-file
    group that shares those same two files hash differently â€” adding a new
    duplicate to a previously-dismissed group must produce a new signature so
    the (now-different) group can resurface.
    """
    return hashlib.sha256("|".join(sorted(identities)).encode("utf-8")).hexdigest()


class _UnionFind:
    def __init__(self, n: int):
        self.parent = list(range(n))

    def find(self, i: int) -> int:
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def _image_dimensions(path: Path) -> tuple[int, int]:
    """Cheap: PIL reads only the header for .size."""
    try:
        from PIL import Image

        register_heif()
        with Image.open(str(path)) as im:
            return im.size
    except Exception:
        return (0, 0)


def _phash_bits(phash) -> int:
    return int(str(phash), 16)


def keeper_key(f: DuplicateFile) -> tuple:
    """Higher is better: most pixels, then largest file, then a named folder
    over a generic one (TEST*/TEMP*/Unknown/Unnamed/...), then oldest (PRD F1.4)."""
    named_folder = not keeper.is_generic_folder(f.path.parent.name)
    return (f.pixels, f.size, named_folder, -f.mtime)


def _pick_best(files: list[DuplicateFile]) -> None:
    """Mark the keeper (core/keeper.py). A shorter version, however sharp, lacks the rest of the video."""
    best = keeper.choose([keeper.Candidate(str(f.path), f.pixels, f.size, f.mtime, f.duration) for f in files])
    for i, f in enumerate(files):
        f.is_best = i == best


def find_duplicates(
    files: list[ScannedFile],
    near_threshold: int = DEFAULT_NEAR_THRESHOLD,
    progress: Callable[[int, int], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    file_timeout_seconds: float = DEFAULT_FILE_TIMEOUT_SECONDS,
    conn: sqlite3.Connection | None = None,
    library_root: Path | None = None,
) -> list[DuplicateGroup]:
    """Detect duplicate groups. `conn`/`library_root` are optional: when
    given, per-file hash/phash sources the persisted `files` cache
    (core.ingest.lookup_file_cache/store_file_cache) instead of unconditionally
    rehashing, so a rescan of an unchanged library reads nothing but the DB â€”
    this is what makes rescans of large libraries cheap (Performance & Ingest
    V4 Phase 1). Omitting them keeps the original always-rehash behavior
    (every existing caller/test that doesn't pass a library's DB connection
    is unaffected).

    Caching applies to every image (which already pays the phash decode cost
    below, so caching the exact hash alongside it is nearly free) but only to
    non-image media when it's actually needed for exact-duplicate grouping
    (`size_counts[f.size] > 1`) â€” a unique-size video, the actually expensive
    case the original size-skip optimization targeted, is never forced
    through a full hash read just to prime the cache.

    Threading note: sqlite3 connections cannot be shared across threads, so
    all DB access here happens on the calling thread only â€” cache lookups
    before files are handed to the pool, cache writes after the pool
    completes. The pool workers themselves only ever do file I/O. Mirrors
    core.faces.scan's hash_batch, which has the identical constraint.
    """
    media = [f for f in files if f.is_media]
    entries: list[DuplicateFile] = []
    phashes: list[object | None] = []

    total = len(media)
    # One progress bar for the whole check: every file is read, then every video is fingerprinted.
    progress_total = total + sum(1 for f in media if f.kind == KIND_VIDEO)
    caching = conn is not None and library_root is not None

    # Two byte-exact duplicates must share the same file size (from stat(),
    # already known from scan_folder â€” no I/O). A file whose size is unique
    # in the library can never be an exact duplicate of anything, so skip its
    # full content hash entirely â€” the dominant cost on large/video files.
    size_counts: dict[int, int] = {}
    for f in media:
        size_counts[f.size] = size_counts.get(f.size, 0) + 1

    # Cache lookups are DB reads and must happen on this thread only (see
    # threading note above) â€” resolved before any file reaches the pool.
    cache_by_index: list[object | None] = [None] * total
    if caching:
        renamed.adopt_renamed(conn, library_root, media)  # type: ignore[arg-type]
        for i, f in enumerate(media):
            cache_by_index[i] = lookup_file_cache(conn, library_root, f)  # type: ignore[arg-type]

    def _process(f: ScannedFile, needs_hash: bool, cached) -> tuple:
        if cached is not None:
            phash = _hex_to_imagehash(cached.phash) if cached.phash else None
            return cached.content_hash, cached.width or 0, cached.height or 0, phash, None
        if needs_hash and f.size >= _LOG_BIG_FILE_BYTES:
            logger.info("dedupe: reading %s in full (%.1f GB) to compare it", f.path, f.size / 1024**3)
        if f.kind == KIND_IMAGE and f.size <= IN_MEMORY_MAX_BYTES:
            data = f.path.read_bytes()
            content_hash = hash_bytes(data) if needs_hash else None
            width, height, text = picture_facts(data)
        else:
            content_hash = hash_file(f.path) if needs_hash else None
            width, height, text = picture_facts(f.path) if f.kind == KIND_IMAGE else (0, 0, None)
        to_store = None
        if caching and content_hash is not None:
            to_store = (content_hash, text, width, height)
        return content_hash, width, height, _hex_to_imagehash(text) if text else None, to_store

    limiter = threading.Semaphore(MAX_LEAKED_STALL_THREADS)

    def _task(f: ScannedFile, cached) -> tuple | None:
        # Wrapped in run_with_timeout so a genuinely stalled read costs a leaked daemon thread,
        # not a pool worker; the pool keeps its full concurrency for the rest of the scan.
        needs_hash = size_counts[f.size] > 1 or (caching and f.kind == KIND_IMAGE)
        try:
            outcome = run_with_timeout(
                lambda: _process(f, needs_hash, cached),
                hash_timeout_for(f.size, floor=file_timeout_seconds),
                limiter,
            )
        except Exception:
            # One file's failure must never end the whole scan (project
            # invariant). Vanishing mid-scan raises OSError; once many
            # stalls have already leaked threads, even spawning the
            # watchdog thread itself can fail â€” skip either way.
            return None
        if outcome is TIMED_OUT:
            logger.warning(
                "dedupe: skipping %s - timed out after %.0fs reading it (likely a "
                "cloud-sync placeholder or a stalled network/encrypted-drive read)",
                f.path, hash_timeout_for(f.size, floor=file_timeout_seconds),
            )
            return None
        return outcome  # type: ignore[return-value]

    # The pool finishes files out of order, so results are written back by
    # each file's position in `media` â€” entries/phashes below must stay
    # index-aligned. None marks a skipped file (timeout or vanished).
    results: list[tuple | None] = [None] * total
    stage = time.monotonic()
    # A file the index already knows needs no read and no time limit: no thread, no waiting.
    for i, f in enumerate(media):
        if cache_by_index[i] is not None:
            results[i] = _process(f, False, cache_by_index[i])
    done = sum(c is not None for c in cache_by_index)
    if progress is not None and done:
        progress(done, progress_total)
    with ThreadPoolExecutor(_workers(media)) as pool, \
            ThreadPoolExecutor(picture_readers(media[0].path) if media else 1) as pictures:
        futures = {(pictures if f.kind == KIND_IMAGE else pool).submit(_task, f, cache_by_index[i]): i
                   for i, f in enumerate(media) if cache_by_index[i] is None}
        for fut in as_completed(futures):
            i = futures[fut]
            results[i] = fut.result()
            # Saved as it arrives (this thread owns `conn`), so a cancelled or cut-off scan
            # keeps what it has read.
            if caching and results[i] is not None and results[i][4] is not None:
                store_file_cache(conn, library_root, media[i], *results[i][4])  # type: ignore[arg-type]
            done += 1
            if progress is not None:
                progress(done, progress_total)
            if should_cancel is not None and should_cancel():
                # Unstarted tasks never run; in-flight reads finish on their
                # own (each bounded by file_timeout_seconds), same worst-case
                # wait as the old per-file loop.
                for pending in futures:
                    pending.cancel()
                return []

    logger.info(
        "dedupe: fingerprints for %d files in %.1fs (%d from cache, %d needed a full read, %d skipped)",
        total, time.monotonic() - stage, sum(c is not None for c in cache_by_index),
        sum(1 for f in media if size_counts[f.size] > 1), sum(r is None for r in results),
    )
    for i, f in enumerate(media, 1):
        outcome = results[i - 1]
        if outcome is None:
            continue
        content_hash, width, height, phash, _ = outcome
        if content_hash is None or content_hash == EMPTY_HASH:
            # Per-file sentinel (not a shared ""): guarantees it can never
            # collide with another unhashed file in by_hash below, and always
            # compares unequal to every other hash in the near-edge
            # classifier, so exact/near labeling stays correct.
            content_hash = f"\x00uniq:{i}"

        entries.append(
            DuplicateFile(
                path=f.path, size=f.size, mtime=f.mtime, kind=f.kind,
                content_hash=content_hash, width=width, height=height,
            )
        )
        phashes.append(phash)

    uf = _UnionFind(len(entries))
    near_edge = [False] * len(entries)

    # Exact: same content hash.
    by_hash: dict[str, list[int]] = {}
    for i, e in enumerate(entries):
        by_hash.setdefault(e.content_hash, []).append(i)
    for idxs in by_hash.values():
        for j in idxs[1:]:
            uf.union(idxs[0], j)

    # Near: pHash hamming distance within threshold (images only). Still every pair, but each
    # picture is compared with all later ones at once (XOR + popcount in numpy): pair by pair in
    # Python this was ~200M comparisons for a 20,000-picture folder.
    # ponytail: O(n^2) vectorised; a BK-tree if folders reach hundreds of thousands of pictures.
    stage = time.monotonic()
    hashed = [(i, h) for i, h in enumerate(phashes) if h is not None and tells_apart(str(h))]
    if len(hashed) > 1:
        import numpy as np

        idx = [i for i, _ in hashed]
        bits = np.array([_phash_bits(h) for _, h in hashed], dtype=np.uint64)
        pairs = []
        for a in range(len(hashed) - 1):
            distance = np.bitwise_count(bits[a + 1:] ^ bits[a])
            pairs += [(int(distance[b]), a, a + 1 + int(b)) for b in np.nonzero(distance <= near_threshold)[0]]
        # Two sets join only when every picture in one looks like every picture in the other.
        # Joining on a single pair chained a series into one set although its ends differ.
        position = {i: a for a, i in enumerate(idx)}
        members: dict[int, list[int]] = {}
        for i in range(len(entries)):
            members.setdefault(uf.find(i), []).append(i)
        for _, a, b in sorted(pairs):
            i, j = idx[a], idx[b]
            first, second = uf.find(i), uf.find(j)
            if first != second:
                mine = [position[m] for m in members[first] if m in position]
                theirs = bits[[position[m] for m in members[second] if m in position]]
                if any((np.bitwise_count(theirs ^ bits[m]) > near_threshold).any() for m in mine):
                    continue
                uf.union(i, j)
                members[first] += members.pop(second)
            if entries[i].content_hash != entries[j].content_hash:
                near_edge[i] = near_edge[j] = True

    logger.info("dedupe: compared %d pictures for look-alikes in %.1fs", len(hashed), time.monotonic() - stage)

    # Videos: the same video in another encoding has other bytes; match by fingerprint.
    video_progress = None
    if progress is not None:
        def video_progress(done: int, todo: int) -> None:
            progress(progress_total - todo + done, progress_total)  # videos with a cached fingerprint count as done
    vsigs = _video_signatures(entries, conn if caching else None, library_root, video_progress, should_cancel, limiter)
    if should_cancel is not None and should_cancel():
        return []
    stage = time.monotonic()
    vidx = list(vsigs)
    for a, b in video_signature.matching_pairs([vsigs[i] for i in vidx]):
        i, j = vidx[a], vidx[b]
        uf.union(i, j)
        if entries[i].content_hash == entries[j].content_hash:
            continue
        if video_signature.may_share_stream(vsigs[i], vsigs[j]):
            for k in (i, j):
                vsigs[k] = _with_stream(entries[k], vsigs[k], conn if caching else None, library_root, limiter)
        # The same video data under another creation date is an exact copy, not a look-alike.
        if not video_signature.same_stream(vsigs[i], vsigs[j]):
            near_edge[i] = near_edge[j] = True
    for i, sig in vsigs.items():
        entries[i].width, entries[i].height = sig.width, sig.height
        entries[i].duration = sig.duration
    logger.info("dedupe: compared %d videos for look-alikes in %.1fs", len(vsigs), time.monotonic() - stage)

    # Longer versions join a set only when every pair of its different-length videos continues one
    # another. Two different videos that both start with the same short clip are not one video:
    # keeping the longest would remove the other, so those stay in their own sets.
    base_root = [uf.find(i) for i in range(len(entries))]
    longer = _longer_pairs(entries, vsigs, limiter, conn if caching else None, library_root)
    for i, j in longer:
        uf.union(i, j)
    linked = {frozenset((base_root[i], base_root[j])) for i, j in longer}
    stage = time.monotonic()
    clusters: dict[int, list[int]] = {}
    for i in range(len(entries)):
        clusters.setdefault(uf.find(i), []).append(i)
    index_groups: list[tuple[list[int], bool]] = []
    for idxs in clusters.values():
        roots = sorted({base_root[i] for i in idxs})
        if len(roots) == 1:
            index_groups.append((idxs, False))
        elif all(frozenset(p) in linked for p in itertools.combinations(roots, 2)):
            index_groups.append((idxs, True))
        else:
            logger.info("dedupe: %d videos start alike but go different ways; not grouped as longer versions", len(idxs))
            for root in roots:
                index_groups.append(([i for i in idxs if base_root[i] == root], False))

    groups: list[DuplicateGroup] = []
    by_path = {f.path: f for f in media}
    for idxs, is_longer in index_groups:
        if len(idxs) < 2:
            continue
        for i in idxs:
            e = entries[i]
            if e.content_hash.startswith("\x00uniq:"):
                # A sentinel-hash file can only ever join a group via a
                # perceptual-hash edge (its by_hash bucket has size 1), so it
                # is guaranteed to have a real phash here.
                phash = phashes[i]
                if phash is not None:
                    e.identity = f"phash:{phash}"
                elif i in vsigs:
                    e.identity = "vhash:" + hashlib.blake2b(
                        video_signature.encode(replace(vsigs[i], stream=None)).encode(), digest_size=16).hexdigest()
                else:
                    e.identity = e.content_hash
            else:
                e.identity = e.content_hash
        group_files = [entries[i] for i in idxs]
        # Size in pixels decides which copy to keep. A record from before it was stored is
        # read once, and stored.
        for e in group_files:
            if e.kind == KIND_IMAGE and not e.width:
                dims = run_with_timeout(lambda p=e.path: _image_dimensions(p), file_timeout_seconds, limiter)
                if dims is not TIMED_OUT:
                    e.width, e.height = dims
                    if caching and e.width and not e.content_hash.startswith("\x00uniq:"):
                        store_file_cache(conn, library_root, by_path[e.path], e.content_hash, None,  # type: ignore[arg-type]
                                         e.width, e.height)
        _pick_best(group_files)
        match = "longer" if is_longer else "near" if any(near_edge[i] for i in idxs) else "exact"
        group_files.sort(key=lambda f: (not f.is_best, str(f.path)))
        groups.append(DuplicateGroup(files=group_files, match=match))

    groups.sort(key=lambda g: str(g.files[0].path))
    logger.info("dedupe: built %d groups in %.1fs", len(groups), time.monotonic() - stage)
    return groups


_VIDEO_SIGNATURE_TIMEOUT_SECONDS = 30.0  # a fingerprint reads three short slices, whatever the file size
_STALLS_BEFORE_GIVING_UP = 8  # a drive that stalls this many videos in a row is not answering: stop asking it
_SLOW_VIDEO_RETRY_SECONDS = 24 * 3600  # a video that timed out is not tried again for a day (or until it changes)


def _with_stream(entry: DuplicateFile, sig: "video_signature.VideoSignature", conn: sqlite3.Connection | None,
                 library_root: Path | None, limiter: threading.Semaphore | None) -> "video_signature.VideoSignature":
    """`sig` with its stream digest, read and kept once. Unread when the file can't be read now."""
    if sig.stream is not None:
        return sig
    try:
        got = run_with_timeout(lambda: video_signature.with_stream(entry.path, sig), _VIDEO_SIGNATURE_TIMEOUT_SECONDS, limiter)
    except Exception:
        logger.warning("dedupe: cannot read the frame table of %s", entry.path, exc_info=True)
        return sig
    if got is TIMED_OUT:
        return sig
    if conn is not None:
        rel = entry.path.relative_to(library_root).as_posix()  # type: ignore[arg-type]
        tails = cached_tails(conn, rel, entry.size, entry.mtime)
        store_tails(conn, rel, entry.size, entry.mtime, video_signature.encode(got), tails)
    return got


def video_signatures(conn: sqlite3.Connection, library_root: Path, files: list[tuple[str, int, float]],
                     progress: Callable[[int, int], None] | None = None,
                     should_cancel: Callable[[], bool] | None = None,
                     workers: int | None = None) -> dict[str, "video_signature.VideoSignature"]:
    """Fingerprints of these videos (relative path, size, mtime), taken and kept for those that have none."""
    entries = [DuplicateFile(library_root / rel, size, mtime, KIND_VIDEO, "") for rel, size, mtime in files]
    got = _video_signatures(entries, conn, library_root, progress, should_cancel, threading.Semaphore(MAX_LEAKED_STALL_THREADS), workers)
    return {files[i][0]: sig for i, sig in got.items()}


def relabel_same_videos(conn: sqlite3.Connection, library_root: Path, seconds: float = 30.0) -> int:
    """Look-alike sets of the last check whose videos all carry the same data become exact copies,
    without a new check; on a slow drive as many as `seconds` allow, the rest next time. Returns how many."""
    until = time.monotonic() + seconds
    scan = load_scan(conn)
    ids = []
    for group in scan.groups if scan else ():
        files = [m for m in group.files if m.resolution != "trashed"]
        if group.match != "near" or len(files) < 2 or any(m.kind != KIND_VIDEO for m in files):
            continue
        sigs = []
        for m in files:
            text = cached_video_signature(conn, m.path, m.size, m.mtime)
            try:
                sig = video_signature.decode(text) if text and video_signature.slow_since(text) is None else None
            except (ValueError, IndexError):
                sig = None
            if sig is None or sig.stream is None and time.monotonic() > until or sigs and not video_signature.may_share_stream(sigs[0], sig):
                break
            entry = DuplicateFile(library_root / m.path, m.size, m.mtime, m.kind, "")
            sigs.append(_with_stream(entry, sig, conn, library_root, None))
            if not video_signature.same_stream(sigs[0], sigs[-1]):
                break
        else:
            ids.append(group.id)
    set_match(conn, ids, "exact")
    if ids:
        logger.info("dedupe: %d look-alike sets hold the same video saved twice; they are exact copies now", len(ids))
    return len(ids)


def _longer_pairs(
    entries: list[DuplicateFile],
    vsigs: dict[int, "video_signature.VideoSignature"],
    limiter: threading.Semaphore,
    conn: sqlite3.Connection | None = None,
    library_root: Path | None = None,
) -> list[tuple[int, int]]:
    """(shorter, longer) entry pairs where the longer video starts with the whole shorter one.
    Only videos whose first frames agree are read again, a few frames each, once: the frames are
    kept with the video's fingerprint."""
    started = time.monotonic()
    vidx = list(vsigs)
    sigs = [vsigs[i] for i in vidx]
    by_long: dict[int, list[int]] = {}
    for short, long in video_signature.start_pairs(sigs):
        by_long.setdefault(long, []).append(short)

    def _where(long: int) -> tuple[str, int, float]:
        e = entries[vidx[long]]
        return e.path.relative_to(library_root).as_posix(), e.size, e.mtime  # type: ignore[arg-type]

    # Database reads and writes stay on this thread.
    known = {long: cached_tails(conn, *_where(long)) if conn is not None else {} for long in by_long}

    def _one(long: int, shorts: list[int]) -> tuple[int, dict, list[tuple[int, int]]]:
        times = [t for s in shorts for t in video_signature.continue_times(sigs[s])]
        path = entries[vidx[long]].path
        frames = {t: known[long][f"{t:.3f}"] for t in times if f"{t:.3f}" in known[long]}
        unread = [t for t in times if t not in frames]
        taken: dict = {}
        if unread:
            try:
                outcome = run_with_timeout(lambda: video_signature.hashes_at(path, unread),
                                           _VIDEO_SIGNATURE_TIMEOUT_SECONDS, limiter)
            except Exception:
                logger.exception("dedupe: cannot read %s to compare it with shorter versions", path)
                return long, {}, []
            if outcome is TIMED_OUT:
                logger.warning("dedupe: skipping longer-version check of %s - timed out", path)
                return long, {}, []
            frames.update(zip(unread, outcome))
            taken = {f"{t:.3f}": frames[t] for t in unread}
        found, step = [], len(times) // len(shorts)
        for k, s in enumerate(shorts):
            if video_signature.continues(sigs[s], [frames[t] for t in times[k * step:(k + 1) * step]]):
                found.append((vidx[s], vidx[long]))
        return long, taken, found

    pairs: list[tuple[int, int]] = []
    with ThreadPoolExecutor(max_workers=_workers(entries)) as pool:
        for long, taken, found in pool.map(lambda item: _one(*item), by_long.items()):
            pairs.extend(found)
            if taken and conn is not None:
                store_tails(conn, *_where(long), video_signature.encode(sigs[long]), known[long] | taken)
    logger.info(
        "dedupe: %d longer versions among %d videos that start alike, in %.1fs",
        len(pairs), sum(len(s) for s in by_long.values()), time.monotonic() - started,
    )
    return pairs


def _video_signatures(
    entries: list[DuplicateFile],
    conn: sqlite3.Connection | None,
    library_root: Path | None,
    progress: Callable[[int, int], None] | None,
    should_cancel: Callable[[], bool] | None,
    limiter: threading.Semaphore,
    workers: int | None = None,
) -> dict[int, "video_signature.VideoSignature"]:
    """Fingerprint of every readable video in `entries`, by index. Cached in the library DB
    (lookups and writes on this thread only, like the hash cache above)."""
    started = time.monotonic()
    videos = [i for i, e in enumerate(entries) if e.kind == KIND_VIDEO]
    rel = {i: entries[i].path.relative_to(library_root).as_posix() for i in videos} if conn is not None else {}
    # Fingerprinted before anyone knew that only half of the file is there.
    half = {r["path"] for r in conn.execute("SELECT path FROM unprocessed_files WHERE reason = 'incomplete'")} if conn is not None else set()
    found: dict[int, video_signature.VideoSignature] = {}
    todo: list[int] = []
    unreadable = 0
    slow = 0
    for i in videos:
        text = cached_video_signature(conn, rel[i], entries[i].size, entries[i].mtime) if conn is not None else None
        if text is None:
            todo.append(i)
            continue
        since = video_signature.slow_since(text)
        if since is not None:
            if time.time() - since < _SLOW_VIDEO_RETRY_SECONDS:
                slow += 1
                unreadable += 1
            else:
                todo.append(i)
            continue
        try:
            sig = video_signature.decode(text)
        except (ValueError, IndexError):
            todo.append(i)  # from another version: take it again
            continue
        if sig is None:
            unreadable += 1
        elif rel and rel[i] in half:
            todo.append(i)
        else:
            found[i] = sig
    cached = len(videos) - len(todo)

    def _one(i: int):
        """(fingerprint, failure reason, remember it: "broken" for the file's own fault, "slow" for a timeout)."""
        path = entries[i].path

        def _compute():
            # Half a video opens and shows its first frames, so it would pass for another version of the whole one.
            if why_not(path) != "decode_failed":
                raise ValueError("only part of this file is here")
            return video_signature.compute(path)

        try:
            outcome = run_with_timeout(_compute, _VIDEO_SIGNATURE_TIMEOUT_SECONDS, limiter)
        except Exception as exc:
            # Undecodable data, no video stream or no duration is the file's own fault: remember it.
            # Anything else (file locked or gone, decoder library missing) may pass: retry next scan.
            broken = isinstance(exc, (ValueError, IndexError)) and not isinstance(exc, OSError)
            return None, f"{type(exc).__name__}: {exc}", "broken" if broken else ""
        if outcome is TIMED_OUT:
            return None, f"timed out after {_VIDEO_SIGNATURE_TIMEOUT_SECONDS:.0f}s", "slow"
        return outcome, "", ""

    stalled = 0
    with ThreadPoolExecutor(max_workers=workers or _workers(entries)) as pool:
        futures = {pool.submit(_one, i): i for i in todo}
        for done, fut in enumerate(as_completed(futures), 1):
            i = futures[fut]
            sig, reason, remember = fut.result()
            stalled = stalled + 1 if remember == "slow" else 0 if sig is not None else stalled
            if sig is None:
                unreadable += 1
                logger.warning("dedupe: cannot fingerprint video %s - %s", entries[i].path, reason)
            else:
                found[i] = sig
            if conn is not None and (sig is not None or remember):
                # Saved as it arrives, so a scan that is cut off keeps it.
                text = video_signature.encode_slow() if remember == "slow" else video_signature.encode(sig)
                store_video_signatures(conn, [(rel[i], entries[i].size, entries[i].mtime, text)])
            if progress is not None:
                progress(done, len(todo))
            if should_cancel is not None and should_cancel():
                for pending in futures:
                    pending.cancel()
                break
            if stalled >= _STALLS_BEFORE_GIVING_UP:
                logger.warning("dedupe: %d videos in a row did not open in time; the other %d wait for the next scan",
                               stalled, len(todo) - done)
                for pending in futures:
                    pending.cancel()
                break
    logger.info(
        "dedupe: video fingerprints for %d videos in %.1fs (%d from cache, %d taken now, %d unreadable, %d too slow to open lately)",
        len(videos), time.monotonic() - started, cached, len(todo), unreadable, slow,
    )
    return found
