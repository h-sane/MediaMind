"""Tests for core/faces/scan.py's make_face_scan_runner — model-free (FakeColorProvider).

Nothing in the existing suite calls this runner directly: test_scans_api.py only
exercises "dedupe" jobs through the API, and the persons/organize test files call
persist_face_scan directly, bypassing the runner's phase-1/phase-2 logic entirely.
That left three session-7 fixes (COALESCE on decoded_ok, not caching decode
failures, stale-faces pruning) with no coverage of the code that actually
contains them.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image
from mediamind.core import hashing
from mediamind.core.faces.scan import make_face_scan_runner
from mediamind.providers.fake import FakeColorProvider
from mediamind.store.db import open_library_db

from conftest import written_long_ago

PROVIDER = "fake-color"


class _StubCtx:
    """Minimal JobContext stand-in — the runner only needs job_id, cancelled(), report_progress()."""

    job_id = "test-scan"

    def cancelled(self) -> bool:
        return False

    def report_progress(self, done: int, total: int, phase: str = "", detail=None, stats=None) -> None:
        pass


@pytest.fixture
def conn(tmp_path: Path):
    c = open_library_db(tmp_path)
    yield c
    c.close()


def _run(library_root: Path):
    runner = make_face_scan_runner(
        library_root, lambda: FakeColorProvider(), PROVIDER, pending_for_named=True
    )
    return runner(_StubCtx())


def test_stalled_hash_is_skipped_not_hung(tmp_path: Path, conn, monkeypatch):
    """Bug reproduction: a stalled read (Cryptomator/other network mount gone
    unresponsive) inside hash_file() must not freeze the whole face scan —
    mirrors test_dedupe.py's test_stalled_file_is_skipped_not_hung for the
    sibling code path."""
    import time

    import mediamind.core.faces.scan as scan_mod

    real_hash_file = hashing.hash_file

    def hanging_hash_file(path: Path) -> str:
        if path.name == "stalled.jpg":
            time.sleep(10)  # far longer than the monkeypatched timeout below
        return real_hash_file(path)

    monkeypatch.setattr(hashing, "hash_file", hanging_hash_file)
    _pictures_read_through(monkeypatch, hanging_hash_file)
    monkeypatch.setattr(scan_mod, "DEFAULT_HASH_TIMEOUT_SECONDS", 3)
    monkeypatch.setattr(scan_mod, "SECOND_CHANCE_TIMEOUT_SECONDS", 3)  # the patient retry stalls too

    Image.new("RGB", (64, 64), (255, 0, 0)).save(tmp_path / "stalled.jpg")
    Image.new("RGB", (64, 64), (0, 0, 255)).save(tmp_path / "blue.jpg")

    summary = _run(tmp_path)

    # The stalled file is skipped (never hashed), the rest of the scan still
    # completes in the same call instead of hanging forever.
    assert summary["files"] == 2
    assert summary["faces"] == 1
    row = conn.execute("SELECT COUNT(*) FROM files WHERE path = ?", ("stalled.jpg",)).fetchone()[0]
    assert row == 0, "a timed-out hash must not upsert a files row"
    # It is not silently dropped: it is kept, with the reason, for the user to see.
    kept = conn.execute("SELECT path, reason, attempts FROM unprocessed_files").fetchall()
    assert [(r["path"], r["reason"], r["attempts"]) for r in kept] == [("stalled.jpg", "read_timeout", 1)]


def test_a_file_that_only_stalled_once_is_recovered_by_the_second_chance(tmp_path: Path, conn, monkeypatch):
    """The busy first pass can time a healthy-but-slow file out; the patient retry
    (read alone, longer budget) picks it up, so it is scanned and not listed."""
    import time

    import mediamind.core.faces.scan as scan_mod

    real_hash_file = hashing.hash_file
    calls = {"stalled.jpg": 0}

    def flaky_hash_file(path: Path) -> str:
        if path.name in calls:
            calls[path.name] += 1
            if calls[path.name] == 1:
                time.sleep(3)  # longer than the first-pass timeout below
        return real_hash_file(path)

    monkeypatch.setattr(hashing, "hash_file", flaky_hash_file)
    monkeypatch.setattr(scan_mod, "DEFAULT_HASH_TIMEOUT_SECONDS", 0.2)

    Image.new("RGB", (64, 64), (255, 0, 0)).save(tmp_path / "stalled.jpg")
    Image.new("RGB", (64, 64), (0, 0, 255)).save(tmp_path / "blue.jpg")

    summary = _run(tmp_path)

    assert summary["faces"] == 2 and summary["unreadable_files"] == 0
    assert conn.execute("SELECT COUNT(*) FROM unprocessed_files").fetchone()[0] == 0


def _pictures_read_through(monkeypatch, hook):
    """A picture is read once into memory, so a stalled or failing drive shows up in that read."""
    real = Path.read_bytes

    def read(path):
        if path.suffix == ".jpg":
            hook(path)
        return real(path)

    monkeypatch.setattr(Path, "read_bytes", read)


def test_a_read_error_on_the_second_chance_skips_the_file_not_the_scan(tmp_path: Path, conn, monkeypatch):
    """Bug reproduction (2026-12-05): a file that timed out in the first pass and
    then raised OSError (Errno 22 on an encrypted-drive vault) in the patient retry
    ended the whole scan. It must be listed as unreadable and the scan finish."""
    import time

    import mediamind.core.faces.scan as scan_mod

    real_hash_file = hashing.hash_file
    calls = {"broken.jpg": 0}

    def failing_hash_file(path: Path) -> str:
        if path.name in calls:
            calls[path.name] += 1
            if calls[path.name] == 1:
                time.sleep(3)
            else:
                raise OSError(22, "Invalid argument")
        return real_hash_file(path)

    monkeypatch.setattr(hashing, "hash_file", failing_hash_file)
    _pictures_read_through(monkeypatch, failing_hash_file)
    monkeypatch.setattr(scan_mod, "DEFAULT_HASH_TIMEOUT_SECONDS", 0.2)

    Image.new("RGB", (64, 64), (255, 0, 0)).save(tmp_path / "broken.jpg")
    Image.new("RGB", (64, 64), (0, 0, 255)).save(tmp_path / "blue.jpg")

    summary = _run(tmp_path)

    assert calls["broken.jpg"] == 2
    assert summary["faces"] == 1
    kept = conn.execute("SELECT path, reason FROM unprocessed_files").fetchall()
    assert [(r["path"], r["reason"]) for r in kept] == [("broken.jpg", "read_error")]


def test_stalled_video_decode_is_skipped_not_hung(tmp_path: Path, conn, monkeypatch):
    """Bug reproduction (2026-09-03): a video with a corrupted stream can make
    cv2.VideoCapture retry internally for a very long time with no timeout of
    its own. extract_file_faces() must be wrapped the same way hash_file() is
    above, or one bad video freezes the rest of the scan."""
    import time

    import mediamind.core.faces.scan as scan_mod

    real_extract = scan_mod.extract_file_faces

    def hanging_extract(scanned, provider, **kwargs):
        if scanned.path.name == "stalled.mp4":
            time.sleep(10)  # far longer than the monkeypatched timeout below
        return real_extract(scanned, provider, **kwargs)

    monkeypatch.setattr(scan_mod, "extract_file_faces", hanging_extract)
    monkeypatch.setattr(scan_mod, "MAX_FILE_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(scan_mod, "SECOND_CHANCE_TIMEOUT_SECONDS", 0.2)

    (tmp_path / "stalled.mp4").write_bytes(b"not a real video")
    Image.new("RGB", (64, 64), (0, 0, 255)).save(tmp_path / "blue.jpg")

    summary = _run(tmp_path)

    # The stalled video is skipped, the rest of the scan still completes in
    # the same call instead of hanging forever.
    assert summary["files"] == 2
    assert summary["faces"] == 1
    assert summary["unreadable_files"] == 1
    row = conn.execute("SELECT decoded_ok FROM files WHERE path = ?", ("stalled.mp4",)).fetchone()
    assert row["decoded_ok"] == 0


# ---------------------------------------------------------------------------
# Basic sanity
# ---------------------------------------------------------------------------

def test_runner_persists_summary_and_faces(tmp_path: Path, conn):
    Image.new("RGB", (64, 64), (255, 0, 0)).save(tmp_path / "red.jpg")
    Image.new("RGB", (64, 64), (0, 0, 255)).save(tmp_path / "blue.jpg")

    summary = _run(tmp_path)
    assert summary["files"] == 2
    assert summary["faces"] == 2
    assert summary["people"] == 0  # DBSCAN needs >= min_samples (2) per cluster; 1 each -> noise

    faces = conn.execute("SELECT COUNT(*) FROM faces WHERE provider_id = ?", (PROVIDER,)).fetchone()[0]
    assert faces == 2


def test_runner_flags_corrupt_file_unreadable(tmp_path: Path, conn):
    (tmp_path / "corrupt.jpg").write_bytes(b"not a jpeg" * 10)
    written_long_ago(tmp_path)

    summary = _run(tmp_path)
    assert summary["unreadable_files"] == 1
    row = conn.execute("SELECT decoded_ok FROM files WHERE path = ?", ("corrupt.jpg",)).fetchone()
    assert row["decoded_ok"] == 0


# ---------------------------------------------------------------------------
# Fix 4a — upsert_file COALESCE must not clobber decoded_ok on a cache-hit rescan
# ---------------------------------------------------------------------------

def test_rescan_preserves_decoded_ok_on_cache_hit(tmp_path: Path, conn):
    Image.new("RGB", (64, 64), (255, 0, 0)).save(tmp_path / "red.jpg")

    _run(tmp_path)
    row = conn.execute("SELECT decoded_ok FROM files WHERE path = ?", ("red.jpg",)).fetchone()
    assert row["decoded_ok"] == 1

    # Rescan: file unchanged -> phase 2 takes the cache-hit branch and never
    # calls upsert_file again. Phase 1 still upserts decoded_ok=None for every
    # file on every scan; without the COALESCE fix this would null it out.
    _run(tmp_path)
    row = conn.execute("SELECT decoded_ok FROM files WHERE path = ?", ("red.jpg",)).fetchone()
    assert row["decoded_ok"] == 1, "decoded_ok was clobbered by a cache-hit rescan"


# ---------------------------------------------------------------------------
# Fix 4b — decode failures must never be cached, so they're retried every scan
# ---------------------------------------------------------------------------

def test_decode_failure_not_cached(tmp_path: Path, conn):
    (tmp_path / "corrupt.jpg").write_bytes(b"garbage" * 20)
    written_long_ago(tmp_path)

    s1 = _run(tmp_path)
    assert s1["unreadable_files"] == 1

    content_hash = conn.execute("SELECT content_hash FROM files WHERE path = ?", ("corrupt.jpg",)).fetchone()[0]
    cached = conn.execute(
        "SELECT COUNT(*) FROM embeddings WHERE content_hash = ? AND provider_id = ?",
        (content_hash, PROVIDER),
    ).fetchone()[0]
    assert cached == 0, "a decode failure must not create a cache entry (not even a no-faces sentinel)"

    # Rescan (file still unreadable, unchanged bytes): must be retried, not
    # silently treated as a permanent "no faces" cache hit.
    s2 = _run(tmp_path)
    assert s2["unreadable_files"] == 1


# ---------------------------------------------------------------------------
# Fix 13 — stale faces rows pruned when a file disappears between scans
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Fast/slow split — a large video must not block or skip fast files
# ---------------------------------------------------------------------------

def test_slow_video_deferred_to_second_pass_with_interim_persist(tmp_path: Path, conn, monkeypatch):
    """Root-cause regression guard for the "large videos get skipped/block
    everything" bug: a large video is deferred to a second pass, an interim
    persist makes the fast files' results reviewable first, and the video
    still gets fully processed (not skipped) by the end of the run."""
    import mediamind.core.faces.scan as scan_mod

    monkeypatch.setattr(scan_mod, "SLOW_VIDEO_BYTES", 1)  # any video counts as "slow" here

    Image.new("RGB", (64, 64), (255, 0, 0)).save(tmp_path / "red.jpg")
    (tmp_path / "clip.mp4").write_bytes(b"not a real video" * 100)

    phases: list[str] = []

    class _RecordingCtx(_StubCtx):
        def report_progress(self, done: int, total: int, phase: str = "", detail=None, stats=None) -> None:
            if phase:
                phases.append(phase)

    runner = make_face_scan_runner(
        tmp_path, lambda: FakeColorProvider(), PROVIDER, pending_for_named=True
    )
    summary = runner(_RecordingCtx())

    assert summary["files"] == 2
    assert "reviewable" in phases
    # reviewable must fire before the slow video's own hashing/detecting -
    # otherwise the fast pass wasn't actually persisted first.
    reviewable_idx = phases.index("reviewable")
    assert "hashing" in phases[reviewable_idx + 1 :]

    row = conn.execute("SELECT COUNT(*) FROM files WHERE path = ?", ("clip.mp4",)).fetchone()[0]
    assert row == 1, "slow video must still be processed, not skipped"


def test_stale_faces_pruned_after_external_delete(tmp_path: Path, conn):
    Image.new("RGB", (64, 64), (255, 0, 0)).save(tmp_path / "red.jpg")
    Image.new("RGB", (64, 64), (0, 0, 255)).save(tmp_path / "blue.jpg")

    _run(tmp_path)
    red_id = conn.execute("SELECT id FROM files WHERE path = ?", ("red.jpg",)).fetchone()["id"]
    assert conn.execute("SELECT COUNT(*) FROM faces WHERE file_id = ?", (red_id,)).fetchone()[0] == 1

    (tmp_path / "red.jpg").unlink()
    _run(tmp_path)

    assert conn.execute("SELECT COUNT(*) FROM faces WHERE file_id = ?", (red_id,)).fetchone()[0] == 0
    blue_id = conn.execute("SELECT id FROM files WHERE path = ?", ("blue.jpg",)).fetchone()["id"]
    assert conn.execute("SELECT COUNT(*) FROM faces WHERE file_id = ?", (blue_id,)).fetchone()[0] == 1


def test_big_videos_are_fingerprinted_from_slices_not_read_whole(tmp_path: Path, conn, monkeypatch):
    """Reading every byte of an hour of video to name it is what timed big videos out
    on a slow drive. A big video gets a sampled fingerprint; images keep the full hash."""
    import mediamind.core.faces.scan as scan_mod
    from mediamind.core.hashing import SAMPLED_PREFIX, hash_file, sampled_hash

    (tmp_path / "long.mp4").write_bytes(bytes(range(256)) * 4096)  # 1 MiB, not a real video
    Image.new("RGB", (64, 64), (255, 0, 0)).save(tmp_path / "a.jpg")
    monkeypatch.setattr(hashing, "SAMPLED_MIN_BYTES", 1024)
    seen: list[str] = []
    real = hashing.hash_file
    monkeypatch.setattr(hashing, "hash_file", lambda p: (seen.append(p.name), real(p))[1])

    _run(tmp_path)

    assert seen == [], "no video was read whole (the picture is read once into memory)"
    hashes = dict(conn.execute("SELECT path, content_hash FROM files").fetchall())
    assert hashes["long.mp4"].startswith(SAMPLED_PREFIX) and not hashes["a.jpg"].startswith(SAMPLED_PREFIX)
    assert hashes["long.mp4"] == sampled_hash(tmp_path / "long.mp4", 1 << 20)
    assert hashes["a.jpg"] == hash_file(tmp_path / "a.jpg")


def test_duplicate_finder_never_trusts_a_sampled_fingerprint(tmp_path: Path, conn):
    from mediamind.core.ingest import lookup_file_cache
    from mediamind.core.scanner import ScannedFile
    from mediamind.store.persons import upsert_file

    f = tmp_path / "v.mp4"
    f.write_bytes(b"x" * 100)
    st = f.stat()
    upsert_file(conn, "v.mp4", "video", st.st_size, st.st_mtime, "s1:abc", True)
    conn.commit()
    scanned = ScannedFile(path=f, kind="video", size=st.st_size, mtime=st.st_mtime)

    assert lookup_file_cache(conn, tmp_path, scanned) is None
    assert lookup_file_cache(conn, tmp_path, scanned, accept_sampled=True).content_hash == "s1:abc"


def test_parallel_extraction_matches_one_at_a_time(tmp_path: Path, monkeypatch):
    """Files run ahead on worker threads (GPU mode) must give the same faces, in file order,
    as the one-at-a-time path."""
    colours = [(255, 0, 0), (0, 0, 255), (0, 255, 0), (255, 255, 0), (255, 0, 255), (0, 255, 255)]

    def scan(root: Path, workers: str) -> list[tuple[str, int]]:
        root.mkdir()
        for i, c in enumerate(colours * 3):
            Image.new("RGB", (64, 64), c).save(root / f"img_{i:02d}.jpg")
        Image.new("RGB", (64, 64), (0, 0, 0)).save(root / "img_99.jpg")
        (root / "broken.jpg").write_bytes(b"not a picture")
        monkeypatch.setenv("MEDIAMIND_FACE_WORKERS", workers)
        summary = _run(root)
        c = open_library_db(root)
        try:
            rows = c.execute(
                "SELECT f.path, COUNT(fa.id) FROM files f LEFT JOIN faces fa ON fa.file_id = f.id "
                "GROUP BY f.path ORDER BY f.path").fetchall()
        finally:
            c.close()
        return summary["faces"], [tuple(r) for r in rows]

    assert scan(tmp_path / "one", "1") == scan(tmp_path / "three", "3")
