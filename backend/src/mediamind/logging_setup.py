"""Logging configuration for the engine process.

Emits to stderr (captured by the desktop app that spawned the engine, see
`MediaMindEngineService.cs` in the WinUI frontend) and to a rotating file under the app data dir, so
errors from a crashed or closed session are still inspectable afterwards.
"""

from __future__ import annotations

import asyncio
import atexit
import faulthandler
import logging
import logging.handlers
import queue
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Callable

from mediamind.config import logs_dir

LOG_FORMAT = "%(asctime)s %(levelname)-8s %(name)s: %(message)s"


def configure_logging(level: int = logging.INFO, filename: str = "engine.log") -> None:
    """`filename` is per process: two processes rotating one file fail on Windows."""
    root = logging.getLogger()
    root.setLevel(level)
    formatter = logging.Formatter(LOG_FORMAT)

    file_handler = logging.handlers.RotatingFileHandler(
        logs_dir() / filename, maxBytes=5_000_000, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)

    # stderr here is a pipe the desktop host (the WinUI app) reads to show
    # live logs. If that reader ever stops draining it (observed: a WinUI
    # window losing focus can stall the host's async pipe-read loop), a
    # direct StreamHandler.emit() blocks in flush() until the pipe has room
    # again — and since every log call happens synchronously on the caller's
    # thread, including uvicorn's own access logger on the asyncio event-loop
    # thread, that one stalled reader freezes the entire server, not just
    # logging. Routing stderr through a queue + background thread means a
    # stalled reader only blocks that thread; request handling is unaffected.
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    log_queue: queue.Queue = queue.Queue(-1)
    root.addHandler(logging.handlers.QueueHandler(log_queue))
    listener = logging.handlers.QueueListener(log_queue, stream_handler)
    listener.start()
    # Drain and stop it before the interpreter shuts down: a daemon thread still writing to stderr
    # then is a fatal error (a short CLI command ended with exit code 127 after its output).
    atexit.register(listener.stop)
    watch_for_freeze(logs_dir() / f"frozen-{filename}")


def watch_for_freeze(path: Path, after: float = 120.0, beat: float = 20.0) -> None:
    """Writes every thread's stack to `path` when Python itself stops for `after` seconds: native
    code waiting while it holds Python's lock stops every thread, the job stall warning
    (core/jobs.py) included, and nothing is logged (a face scan on 2026-12-22 stood still for four
    minutes past its 90 s file limit). The timer is a C thread that needs no lock; the heartbeat
    below puts it off for as long as Python runs. A PC that slept can leave one harmless entry."""
    out = path.open("a", encoding="utf-8")
    # A crash in native code (access violation) leaves the stacks here too; nothing else records it.
    faulthandler.enable(file=out, all_threads=True)

    def keep_putting_off() -> None:
        armed = reported = 0.0
        while True:
            now = time.monotonic()
            if now - armed >= beat:
                faulthandler.dump_traceback_later(after, file=out)
                armed = now
            stopped = _loop_beat
            if stopped and stopped != reported and now - stopped > LOOP_STOPPED_S and out.tell() < _FREEZE_FILE_MAX:
                reported = stopped
                _write_stacks(out)
            time.sleep(min(beat, 0.5))

    global _freeze_file
    _freeze_file = out
    threading.Thread(target=keep_putting_off, name="freeze-watch", daemon=True).start()
    atexit.register(faulthandler.cancel_dump_traceback_later)


_loop_beat = 0.0  # when the server's loop last ran; 0 while no loop is watched
_freeze_file = None
LOOP_STOPPED_S = 3.0
_FREEZE_FILE_MAX = 5_000_000


def _write_stacks(out) -> None:
    """Every thread's stack, taken with Python's lock. faulthandler's timer takes none, and firing
    it while Python runs has crashed the engine (an access violation in python311.dll): it is left
    for the freeze where nothing in Python can run."""
    names = {t.ident: t.name for t in threading.enumerate()}
    for ident, frame in sys._current_frames().items():
        out.write(f"Thread {names.get(ident, ident)}:\n{''.join(traceback.format_stack(frame))}")
    out.flush()


async def watch_loop() -> None:
    """Every answer leaves through the event loop, so a loop that stands still holds up finished
    pictures too (85 s on 2026-12-23). Each stop longer than LOOP_STOPPED_S is logged, with every
    thread's stack at that moment in the freeze file (written by `watch_for_freeze`'s thread)."""
    global _loop_beat
    out = _freeze_file
    if out is None:  # logging was not set up (tests)
        return
    try:
        while True:
            _loop_beat = before = time.monotonic()
            await asyncio.sleep(0.5)
            stood = time.monotonic() - before - 0.5
            if stood >= LOOP_STOPPED_S:
                logging.getLogger("mediamind").warning(
                    "The engine answered nothing for %.1f s; what every thread did is in %s", stood, out.name)
                out.write(f"^ {time.strftime('%Y-%m-%d %H:%M:%S')}: the loop stood still for {stood:.1f} s\n\n")
                out.flush()
    finally:
        _loop_beat = 0.0


class WebSocketLogHandler(logging.Handler):
    """Fans every log record out to the /v1/progress WebSocket clients (the
    in-app dev log console), on top of the file/stream handlers above.

    Log calls can happen from any job worker thread (see core/jobs.py), not
    just the asyncio event loop thread, so `broadcast` must be marshaled onto
    the loop the same way `JobContext.report_progress` does — a raw call
    here would touch asyncio/WebSocket state from the wrong thread.
    """

    def __init__(self, loop: asyncio.AbstractEventLoop, broadcast: Callable[[logging.LogRecord], None]) -> None:
        super().__init__()
        self._loop = loop
        self._broadcast = broadcast

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._loop.call_soon_threadsafe(self._broadcast, record)
        except RuntimeError:
            pass  # loop closed (e.g. test teardown)


def attach_websocket_handler(
    loop: asyncio.AbstractEventLoop, broadcast: Callable[[logging.LogRecord], None], level: int = logging.INFO
) -> WebSocketLogHandler:
    """Installs the WS log handler on the root logger and returns it so the
    caller can remove it again on shutdown (see `detach_websocket_handler`) —
    important for tests, which create and tear down many app instances in
    one process; the root logger is a global singleton, so leaving handlers
    attached would accumulate one per test.

    Called once from the FastAPI app's lifespan, once the event loop and WS
    connection manager both exist (configure_logging() itself runs earlier,
    before either is available)."""
    handler = WebSocketLogHandler(loop, broadcast)
    handler.setLevel(level)
    logging.getLogger().addHandler(handler)
    return handler


def detach_websocket_handler(handler: WebSocketLogHandler) -> None:
    logging.getLogger().removeHandler(handler)
