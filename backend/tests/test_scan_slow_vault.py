"""A slow encrypted vault is not an offline one (2026-09-28: a new folder's scan stopped with
just its path as the reason).

The watcher's 5-second reachability probe timed out while another scan was reading the vault,
and that "unreachable" verdict was cached for a minute. The new folder's scan then listed
every file, but opening its first index trusted the cached verdict and refused. A second
listing of the same root timed out, and the scan would have reported "0 files" as a success.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from mediamind.core import reachability, scanner
from mediamind.core.scanner import FolderNotResponding, scan_folder
from mediamind.store.db import LibraryOffline, open_library_db


def test_a_listed_folder_counts_as_reachable_despite_a_stale_timeout(tmp_path: Path) -> None:
    root = tmp_path / "new-folder"
    root.mkdir()
    (root / "a.jpg").write_bytes(b"x")
    reachability._cache[str(root)] = (time.monotonic(), False)  # the watcher's timed-out probe

    assert [f.path.name for f in scan_folder(root)] == ["a.jpg"]
    open_library_db(root).close()  # raised LibraryOffline before


def test_a_root_that_never_answers_stops_the_scan_instead_of_finding_nothing(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(scanner, "_list_dir", lambda path, timeout, limiter: None)
    with pytest.raises(FolderNotResponding) as e:
        list(scan_folder(tmp_path, walk_timeout_seconds=0.1))
    assert tmp_path.name in str(e.value)


def test_offline_message_is_a_sentence_and_keeps_the_root(tmp_path: Path) -> None:
    err = LibraryOffline(tmp_path / "Holiday")
    assert "Holiday" in str(err) and "isn't reachable" in str(err)
    assert err.root == str(tmp_path / "Holiday")
