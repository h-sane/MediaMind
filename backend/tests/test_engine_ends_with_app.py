"""An engine whose app was killed ends by itself, after a move in progress."""

from __future__ import annotations

import subprocess
import sys
import threading

import pytest

from mediamind.__main__ import _exit_with_app


@pytest.mark.skipif(sys.platform != "win32", reason="the app is Windows only")
def test_the_engine_ends_when_the_app_is_killed():
    app = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    stopped, left = [], []
    watch = threading.Thread(target=_exit_with_app, daemon=True,
                             args=(app.pid, lambda: [], lambda: stopped.append(True), left.append))
    try:
        watch.start()
        watch.join(1)
        assert watch.is_alive()  # the app is running
        app.kill()
        watch.join(10)
    finally:
        app.kill()
    assert stopped == [True] and left == [0]
