"""A file MediaMind is reading must not stop Explorer from renaming or deleting it or its
folders (on Windows, Python's own open() does)."""

from __future__ import annotations

import os

import pytest

from mediamind.core.hashing import hash_bytes, hash_file
from mediamind.core.shared_open import open_shared


def test_reads_the_whole_file(tmp_path):
    f = tmp_path / "a.bin"
    data = os.urandom(3 * (1 << 20) + 17)
    f.write_bytes(data)
    with open_shared(f) as fh:
        assert fh.read() == data
    assert hash_file(f) == hash_bytes(data)


def test_a_missing_file_raises(tmp_path):
    with pytest.raises(OSError):
        open_shared(tmp_path / "missing.bin")


@pytest.mark.skipif(os.name != "nt", reason="Windows file sharing")
def test_the_file_itself_can_be_renamed_while_it_is_read(tmp_path):
    f = tmp_path / "clip.bin"
    f.write_bytes(b"x" * 4096)
    with open_shared(f) as fh:
        fh.read(10)
        f.rename(tmp_path / "moved.bin")
        assert fh.read(10) == b"x" * 10
    with open(tmp_path / "moved.bin", "rb"):
        with pytest.raises(PermissionError):  # Python's own open() blocks this
            (tmp_path / "moved.bin").rename(tmp_path / "again.bin")


@pytest.mark.skipif(os.name != "nt", reason="Windows file sharing")
def test_new_folders_can_be_made_and_named_beside_a_file_being_read(tmp_path):
    # What Explorer does for New folder: make "New folder", then rename it to the typed name.
    # A file being read in the same folder doesn't stop it, with either kind of open.
    folder = tmp_path / "folder"
    folder.mkdir()
    f = folder / "clip.bin"
    f.write_bytes(b"x")
    for i, opener in enumerate((open_shared, lambda p: open(p, "rb"))):
        with opener(f):
            (folder / "New folder").mkdir()
            (folder / "New folder").rename(folder / f"Person {i}")
            assert (folder / f"Person {i}").is_dir()


@pytest.mark.skipif(os.name != "nt", reason="Windows file sharing")
def test_windows_never_renames_a_folder_above_an_open_file(tmp_path):
    # Whatever the sharing: a folder can't be renamed or moved while a file in it is open.
    # Reads are kept short for this reason.
    folder = tmp_path / "folder"
    folder.mkdir()
    f = folder / "clip.bin"
    f.write_bytes(b"x")
    with open_shared(f):
        with pytest.raises(PermissionError):
            folder.rename(tmp_path / "renamed")
