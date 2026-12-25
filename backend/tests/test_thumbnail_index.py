"""A kept thumbnail is answered from the index alone: a vault file takes seconds just to ask about."""

from pathlib import Path

import pytest

from mediamind.core import thumbnails


@pytest.mark.parametrize("mtime_ns", [1_700_000_000_000_000_000, 1_700_000_000_123_000_000, 1_700_000_000_123_456_700])
def test_found_without_the_file_under_the_old_name_key(mtime_ns):
    thumbnails._disk_put(("n", "a.jpg", "image", 256, mtime_ns, 10), b"kept")
    assert thumbnails.cached_thumbnail("a.jpg", "image", 256, 10, mtime_ns / 1e9, "abc") == b"kept"
    # ...and is now kept by content too, under any name
    assert thumbnails.cached_thumbnail("moved.jpg", "image", 256, 10, 0.0, "abc") == b"kept"


def test_nothing_kept(tmp_path: Path):
    assert thumbnails.cached_thumbnail("b.jpg", "image", 256, 10, 1.0, "none") is None
