"""Run the MediaMind engine server.

    python -m mediamind [--host 127.0.0.1] [--port 0]

With --port 0 (default) a free port is chosen and printed as a single line
`MEDIAMIND_PORT=<port>` on stdout so the Electron main process can read it.
Auth token comes from the MEDIAMIND_TOKEN environment variable (see
api/security.py).

On the one index a second process starts beside it and answers what is on screen (api/pages.py); its
port is printed first, as `MEDIAMIND_PAGES_PORT=<port>`.

MEDIAMIND_DEV_RELOAD=1 (development only, ignored in the packaged engine): the
engine exits as soon as a .py file of the package it was imported from changes,
and the app starts a fresh engine on the new code (MediaMindEngineService), so
engine edits show in the open app without restarting it. Uvicorn's own reload
is not used: on Windows it stops its worker with a Ctrl+C event, which never
reaches an engine started without a console, so it hangs. It waits for running
jobs to finish first.
"""

from __future__ import annotations

import argparse
import logging
import os
import secrets
import socket
import sys
import threading
import time
from pathlib import Path

import uvicorn

from mediamind.api import pages
from mediamind.api.app import create_app
from mediamind.core.jobs import FILE_JOB_TYPES
from mediamind.logging_setup import configure_logging
from mediamind.store.db import reads_unified


def _listen(host: str, port: int) -> socket.socket:
    """Bound and listening before the port is announced, so no other program can take it between."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    s.bind((host, port))
    s.listen(2048)
    return s


def _exit_on_code_change(src: Path, active_jobs, on_pending) -> None:
    import watchfiles

    log = logging.getLogger("mediamind")
    log.info("Engine dev mode: it exits when code under %s changes, and the app restarts it", src)
    for changes in watchfiles.watch(src, watch_filter=watchfiles.PythonFilter()):
        names = ", ".join(sorted({Path(path).name for _, path in changes}))
        on_pending()  # or a busy watcher never leaves a gap to restart in
        waited = None
        while running := active_jobs():
            if waited != running[0].id:
                waited = running[0].id
                log.warning("Engine code changed (%s): restart waits for job %s (%s)", names, waited, running[0].type)
            time.sleep(2)
        log.warning("Engine code changed (%s): exiting so the app starts the new code", names)
        logging.shutdown()
        os._exit(3)


def _exit_with_app(app_pid: int, active_jobs, stop_taking_arrivals, leave=os._exit) -> None:
    """The app stops its engine when it closes. Killed or crashed it can't, and the engine would
    go on reading files and writing the index beside the next one. A move finishes first."""
    import ctypes

    log = logging.getLogger("mediamind")
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.restype = ctypes.c_void_p
    handle = k32.OpenProcess(0x00100000, False, app_pid)  # SYNCHRONIZE
    if not handle:
        log.warning("Can't watch the app (process %s); the engine won't end with it", app_pid)
        return
    k32.WaitForSingleObject(ctypes.c_void_p(handle), 0xFFFFFFFF)
    log.warning("The app is gone: stopping")
    stop_taking_arrivals()
    while any(job.type in FILE_JOB_TYPES for job in active_jobs()):
        time.sleep(2)
    logging.shutdown()
    leave(0)


def _below_the_app() -> None:
    """Run the engine one step below normal CPU priority, model threads included, so the
    app's window always gets the processor first while a scan uses every core. CPU only:
    Windows' background mode would also lower disk priority, but its threads must not share
    locks, and every engine thread shares Python's GIL with the threads serving the app."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        if k32.SetPriorityClass(ctypes.c_void_p(k32.GetCurrentProcess()), 0x4000):  # BELOW_NORMAL_PRIORITY_CLASS
            logging.getLogger("mediamind").info("Engine runs below normal CPU priority, under the app")
    except Exception:
        logging.getLogger("mediamind").exception("Could not lower the engine's CPU priority")


def _release_stdout() -> None:
    """Point stdout at nothing once the port is announced. The app reads the pipe only up to
    that line, so whatever is printed later (InsightFace prints on every model load) fills it,
    and the thread that prints next waits forever: a scan stopped with no error. File
    descriptor 1 itself is replaced, so native libraries are covered too."""
    sys.stdout.flush()
    with open(os.devnull, "w") as devnull:
        os.dup2(devnull.fileno(), sys.stdout.fileno())


def share_python_evenly() -> None:
    """SQLite hands Python's lock back on every row it returns. A thread asking for it again waits
    one switch interval (5 ms, and Windows rounds it up to a 15 ms tick) whenever another thread
    is busy, so a 4,000-row question took 177 s beside two busy threads and 0.14 s without the
    wait. Windows counts this wait in whole milliseconds: anything below one is no wait at all."""
    sys.setswitchinterval(0.0002)


def _serve(app, sock: socket.socket) -> None:
    # log_config=None: skip uvicorn's own logging setup, which installs its
    # own direct-to-stderr handlers on the uvicorn/uvicorn.access loggers,
    # bypassing configure_logging()'s queue-backed handler above (and its
    # protection against a stalled log reader freezing the whole server —
    # see logging_setup.py). Without a handler of their own these loggers
    # propagate to the root logger instead, which does have one.
    # ws_ping_interval=None: on one computer a client that is gone closes its connection, and a ping
    # answered late only cut the progress channel of a busy engine.
    uvicorn.Server(uvicorn.Config(app, log_level="info", log_config=None, ws_ping_interval=None)).run(sockets=[sock])


def _answer_the_screen() -> None:
    sock = pages.take_socket()
    configure_logging(filename="pages.log")
    _serve(create_app(pages_only=True), sock)


def main() -> None:
    share_python_evenly()
    if sys.argv[1:] == ["--pages"]:
        _answer_the_screen()
        return
    configure_logging()
    _below_the_app()
    parser = argparse.ArgumentParser(prog="mediamind-server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0, help="0 = pick a free port")
    args = parser.parse_args()

    sock = _listen(args.host, args.port)
    port = sock.getsockname()[1]
    # Before the engine's own line, the last one the app reads. Kept answers are only right on the one
    # index, so with an index per folder the engine answers everything itself.
    screen = _listen(args.host, 0) if reads_unified() else None
    if screen is not None:
        print(f"MEDIAMIND_PAGES_PORT={screen.getsockname()[1]}", flush=True)
    print(f"MEDIAMIND_PORT={port}", flush=True)
    _release_stdout()
    if not os.environ.get("MEDIAMIND_TOKEN"):
        # Started by hand: still never serve without one. stderr only, so it stays out of the log file.
        os.environ["MEDIAMIND_TOKEN"] = secrets.token_hex(32)
        print(f"MEDIAMIND_TOKEN={os.environ['MEDIAMIND_TOKEN']}", file=sys.stderr, flush=True)

    if screen is not None:
        pages.keep_running(screen)
    app = create_app()
    # The job manager appears when the server starts up, so it is looked up when needed.
    def active_jobs():
        manager = getattr(app.state, "job_manager", None)
        return manager.active_jobs() if manager else []

    def stop_taking_arrivals():
        worker = getattr(app.state, "ingest_worker", None)
        if worker:
            worker.stop()

    app_pid = os.environ.get("MEDIAMIND_APP_PID", "")
    if sys.platform == "win32" and app_pid.isdigit():
        threading.Thread(target=_exit_with_app, args=(int(app_pid), active_jobs, stop_taking_arrivals),
                         daemon=True).start()
    if os.environ.get("MEDIAMIND_DEV_RELOAD") == "1" and not getattr(sys, "frozen", False):
        threading.Thread(target=_exit_on_code_change, args=(Path(__file__).parent, active_jobs, stop_taking_arrivals),
                         daemon=True).start()
    _serve(app, sock)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        logging.getLogger("mediamind").exception("The engine stopped while starting")
        logging.shutdown()
        raise
