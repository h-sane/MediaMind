"""The engine as the app starts it: a process that prints its port and then answers."""

from __future__ import annotations

import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"


@pytest.mark.parametrize("reload", ["0", "1"])
def test_engine_starts_answers_and_asks_for_its_token(tmp_path, reload):
    env = {**os.environ, "MEDIAMIND_DATA_DIR": str(tmp_path), "MEDIAMIND_TOKEN": "secret",
           "MEDIAMIND_DEV_RELOAD": reload, "PYTHONPATH": str(SRC)}
    engine = subprocess.Popen([sys.executable, "-m", "mediamind"], env=env, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=tmp_path)
    try:
        said = next(line for line in engine.stdout if line.startswith("MEDIAMIND_PORT="))  # the pages process may say its own first
        port = int(said.strip().removeprefix("MEDIAMIND_PORT="))
        url = f"http://127.0.0.1:{port}/v1/health"
        request = urllib.request.Request(url, headers={"X-MediaMind-Token": "secret"})
        assert urllib.request.urlopen(request, timeout=30).status == 200
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(url, timeout=10)
        assert refused.value.code == 401
    finally:
        engine.kill()
        engine.wait(timeout=10)
