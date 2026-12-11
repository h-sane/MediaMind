"""Test and temporary folders stay out of the real library."""

from __future__ import annotations

import tempfile
from pathlib import Path

from mediamind.core.libraries import scratch_reason


def test_real_data_refuses_temp_folders_and_code_projects(tmp_path, monkeypatch):
    monkeypatch.delenv("MEDIAMIND_DATA_DIR")  # nothing here writes, so no app data is touched
    assert scratch_reason(tmp_path.resolve()) == "it is a temporary folder"
    assert scratch_reason(Path(__file__).resolve().parent) == "it is inside a code project"
    assert scratch_reason(Path(Path(tempfile.gettempdir()).anchor)) is None


def test_a_separate_data_folder_takes_anything(tmp_path):
    assert scratch_reason(tmp_path.resolve()) is None
