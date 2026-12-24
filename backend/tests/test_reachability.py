import threading
import time
from pathlib import Path

from mediamind.core import reachability


def test_reachable_dir_is_true(tmp_path: Path) -> None:
    assert reachability.is_root_reachable(tmp_path) is True


def test_missing_path_is_false(tmp_path: Path) -> None:
    assert reachability.is_root_reachable(tmp_path / "does-not-exist") is False


def test_hung_probe_is_bounded_and_cached(monkeypatch) -> None:
    calls = []

    class _Slow:
        def __str__(self) -> str:
            return "Z:/offline-share"

        def is_dir(self):  # simulates a wedged network share
            calls.append(1)
            time.sleep(10)
            return True

    root = _Slow()
    monkeypatch.setattr(reachability, "_PROBE_TIMEOUT_SECONDS", 0.2)
    # This test's leaked probe thread holds a permit on _probe_limiter for
    # the full 10s sleep. _probe_limiter is module-level, process-lifetime
    # state (by design — it caps concurrent OS-level probes app-wide), so
    # without an isolated semaphore here this test's leak can starve real
    # reachability checks in unrelated tests that happen to run in the same
    # pytest process shortly afterward.
    monkeypatch.setattr(reachability, "_probe_limiter", threading.Semaphore(reachability._MAX_CONCURRENT_PROBES))
    start = time.monotonic()
    assert reachability.is_root_reachable(root) is False
    assert time.monotonic() - start < 1.0

    # Second call within the TTL must hit the cache, not probe again.
    reachability.is_root_reachable(root)
    assert len(calls) == 1


def test_a_busy_drive_is_not_reported_closed_when_the_probe_slots_are_full(monkeypatch) -> None:
    """Bug reproduction (2026-12-05): a face scan kept an open vault busy, the few probe slots
    filled with slow probes, and every other folder on it was then called offline in no time
    without being probed (150 of 153 folders, in 1.5 s). A folder known to be there must stay
    reachable, and a refused probe must not be cached as offline."""

    class _Folder:
        def __init__(self, key: str) -> None:
            self._key = key

        def __str__(self) -> str:
            return self._key

        def is_dir(self):
            return True

    class _Slow(_Folder):
        def is_dir(self):
            time.sleep(10)
            return True

    monkeypatch.setattr(reachability, "_PROBE_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(reachability, "_CACHE_TTL_SECONDS", 0.0)
    monkeypatch.setattr(reachability, "_probe_limiter", threading.Semaphore(reachability._MAX_CONCURRENT_PROBES))

    known = _Folder("V:/vault/known")
    assert reachability.is_root_reachable(known) is True
    for i in range(reachability._MAX_CONCURRENT_PROBES):
        reachability.is_root_reachable(_Slow(f"V:/vault/slow-{i}"))

    # The slots are all held by stuck probes now; nothing below is actually probed.
    assert reachability.is_root_reachable(known) is True
    never_seen = _Folder("V:/vault/new")
    assert reachability.is_root_reachable(never_seen) is False
    assert str(never_seen) not in reachability._cache


class _Drive:
    """A folder whose drive answers `up` once `free` is set."""

    def __init__(self, key: str, up: bool = True) -> None:
        self._key, self.up, self.free = key, up, threading.Event()

    def __str__(self) -> str:
        return self._key

    def is_dir(self):
        self.free.wait(10)
        return self.up


def _until(what) -> bool:
    end = time.monotonic() + 5
    while not what() and time.monotonic() < end:
        time.sleep(0.01)
    return what()


def test_a_drive_too_busy_to_answer_is_never_shown_as_away(monkeypatch) -> None:
    """Bug reproduction (2026-12-25): an open vault took over 5 s to answer during a scan, and its
    files were shown with "drive isn't connected"."""
    monkeypatch.setattr(reachability, "_PROBE_TIMEOUT_SECONDS", 0.1)
    monkeypatch.setattr(reachability, "_REFRESH_SECONDS", 0.0)
    monkeypatch.setattr(reachability, "_probe_limiter", threading.Semaphore(reachability._MAX_CONCURRENT_PROBES))
    busy = _Drive("V:/busy")
    assert reachability.is_root_reachable(busy) is False  # work that must not hang stays away
    assert all(reachability.reachable_now(busy) for _ in range(5))
    busy.free.set()
    assert _until(lambda: reachability._cache["V:/busy"][1])  # the late answer counts at once


def test_a_drive_that_says_no_late_is_shown_as_away(monkeypatch) -> None:
    monkeypatch.setattr(reachability, "_PROBE_TIMEOUT_SECONDS", 0.1)
    monkeypatch.setattr(reachability, "_probe_limiter", threading.Semaphore(reachability._MAX_CONCURRENT_PROBES))
    dead = _Drive("V:/dead", up=False)
    assert reachability.reachable_now(dead) is True
    dead.free.set()
    assert _until(lambda: not reachability.reachable_now(dead))


def test_many_offline_roots_dont_pay_full_timeout_each(monkeypatch) -> None:
    """A cold sweep across many hung roots (e.g. 44 offline libraries) must
    not cost N * timeout — only the first _MAX_CONCURRENT_PROBES roots should
    actually wait; the rest fail fast once the limiter is saturated, since
    their leaked probe threads are still stuck in the real OS call."""

    class _Slow:
        def __init__(self, key: str) -> None:
            self._key = key

        def __str__(self) -> str:
            return self._key

        def is_dir(self):
            time.sleep(10)
            return True

    monkeypatch.setattr(reachability, "_PROBE_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(reachability, "_probe_limiter", threading.Semaphore(reachability._MAX_CONCURRENT_PROBES))
    roots = [_Slow(f"Z:/offline-{i}") for i in range(12)]

    start = time.monotonic()
    for root in roots:
        assert reachability.is_root_reachable(root) is False
    elapsed = time.monotonic() - start

    # Unbounded would cost ~12 * 0.2s = 2.4s; capped at 4 concurrent probes
    # it should be close to 4 * 0.2s = 0.8s.
    assert elapsed < 1.5
