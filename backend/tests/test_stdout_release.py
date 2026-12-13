"""The app reads the engine's stdout only up to the port line. Anything the engine writes after
that must not fill the pipe and freeze the thread writing it."""

import subprocess
import sys

CHILD = """
import os
from mediamind.__main__ import _release_stdout
print("MEDIAMIND_PORT=1", flush=True)
_release_stdout()
for _ in range(1000):
    print("x" * 1000)          # what a library prints
    os.write(1, b"y" * 1000)   # what native code writes
"""


def test_printing_after_the_port_never_blocks():
    proc = subprocess.Popen([sys.executable, "-c", CHILD], stdout=subprocess.PIPE)
    try:
        assert proc.stdout.readline().startswith(b"MEDIAMIND_PORT=")
        assert proc.wait(timeout=60) == 0  # the pipe is deliberately never read again
    finally:
        proc.kill()
        proc.stdout.close()
