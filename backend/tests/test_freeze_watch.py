"""When native code holds Python's lock, nothing in Python can report it: the freeze watch must."""

from __future__ import annotations

import subprocess
import sys

FREEZE = """
import ctypes, sys, time
from pathlib import Path
from mediamind.logging_setup import watch_for_freeze

def stuck_in_native_code():  # PyDLL keeps Python's lock during the call
    if sys.platform == "win32":
        ctypes.PyDLL("kernel32").Sleep(2500)
    else:
        ctypes.PyDLL(None).usleep(2_500_000)

watch_for_freeze(Path(sys.argv[1]), after=1.0, beat=0.2)
time.sleep(2)  # longer than `after`, but Python runs: no report
print(Path(sys.argv[1]).stat().st_size, flush=True)
if sys.argv[2] == "freeze":
    stuck_in_native_code()
"""


def _run(path, how):
    return subprocess.run([sys.executable, "-c", FREEZE, str(path), how], capture_output=True, text=True, timeout=60)


def test_a_freeze_leaves_every_threads_stack(tmp_path):
    done = _run(tmp_path / "frozen.log", "freeze")
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "0"
    assert "stuck_in_native_code" in (tmp_path / "frozen.log").read_text(encoding="utf-8")


def test_a_process_that_only_waits_reports_nothing(tmp_path):
    done = _run(tmp_path / "frozen.log", "wait")
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "frozen.log").read_text(encoding="utf-8") == ""
