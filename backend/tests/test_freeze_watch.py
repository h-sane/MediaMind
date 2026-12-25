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


BLOCKED_LOOP = """
import asyncio, sys, time
from pathlib import Path
from mediamind import logging_setup

logging_setup.LOOP_STOPPED_S = 0.5
logging_setup.watch_for_freeze(Path(sys.argv[1]), after=30.0, beat=0.1)

def blocks_the_loop():  # Python still runs: the stacks are written by Python, not by the C timer
    time.sleep(2)

async def main():
    watch = asyncio.create_task(logging_setup.watch_loop())
    await asyncio.sleep(0.6)
    blocks_the_loop()
    await asyncio.sleep(0.6)
    watch.cancel()

asyncio.run(main())
"""


def test_a_blocked_loop_leaves_the_stacks(tmp_path):
    done = subprocess.run([sys.executable, "-c", BLOCKED_LOOP, str(tmp_path / "frozen.log")],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    written = (tmp_path / "frozen.log").read_text(encoding="utf-8")
    assert "blocks_the_loop" in written and "the loop stood still" in written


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
