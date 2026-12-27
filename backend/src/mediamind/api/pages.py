"""A second process that answers what is on screen, so nothing in the background can hold it up.

Python runs one thread at a time in a process. While new files are read, copies compared and the
face model loads, the thread that sends answers waits with everyone else: a finished picture took
85 s to leave the engine (2026-12-23). A queue or a priority inside the process only makes that rarer.

So the engine (__main__.py) starts this process beside itself. It runs the same app with only the
questions and answers below, which only need the index. Everything else (jobs, moves, deletes,
watched folders) stays in the engine. The app asks this process for them directly, and the engine when it
is not there (MediaMindEngineService.cs, PagesHandler, holds the same list).

  - It gets its listening socket from the engine, which keeps it open: when this process ends it is
    started again, and what was asked meanwhile waits for it.
  - It ends when the engine does (its stdin closes).
  - It tells the engine when a page waits for an answer, so background reading keeps off the drive.
  - What another process wrote reaches its kept answers through core/marks.py.
"""

from __future__ import annotations

import base64
import logging
import os
import re
import socket
import subprocess
import sys
import threading
import time

logger = logging.getLogger("mediamind.pages")

PAGES = re.compile(
    r"/v1/(health|faces/in-file|fs/thumbnail|fs/preview|libraries|libraries/watch|people-trees|inbox/copies/\d+/thumbnail"
    r"|people-view/(overview|insights|person|person/places|person/faces|folders|folder-files|group-folders"
    r"|persons/[^/]+/\d+/thumbnail)"
    r"|libraries/[^/]+/(pending|role|inbox/ready|duplicates|faces/\d+/thumbnail|duplicates/files/\d+/thumbnail"
    r"|files/thumbnail|people-tree|persons|persons/\d+/media"
    r"|teach/(faces|people|names|closest|examples-elsewhere|stats|no-faces|no-faces/folders|groups|ignored"
    r"|faces/\d+/(frame|in-file))))")


# Answers the user gives, which only write the index: the command line gives them from a process of its
# own too. Not here: whatever starts a job or touches a file (core/jobs.py and core/file_claims.py
# keep two of those apart, and know only their own process).
ANSWERS = re.compile(
    r"(POST /v1/people-view/files|POST /v1/libraries/[^/]+/(teach/examples|teach/examples/remove|pending/decisions|teach/ignored"
    r"|teach/ignored/restore|inbox/confirm|faces/(\d+/)?reject)"
    r"|PUT /v1/libraries/[^/]+/teach/people/\d+/membership|PATCH /v1/libraries/[^/]+/faces/\d+/person)")


def answered_here(method: str, path: str) -> bool:
    return bool(PAGES.fullmatch(path) if method == "GET" else ANSWERS.fullmatch(f"{method} {path}"))


class OnlyPages:
    """Refuses everything that is not in PAGES or ANSWERS."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "http" and not answered_here(scope["method"], scope["path"]):
            await send({"type": "http.response.start", "status": 421, "headers": []})
            await send({"type": "http.response.body", "body": b""})
            return
        await self.app(scope, receive, send)


# --- in the engine -----------------------------------------------------------------------------

_QUICK_S = 10.0  # one that ends sooner could not start
_TRIES = 3


def keep_running(sock: socket.socket) -> None:
    """Starts the process and starts it again whenever it ends. After three that could not start the
    socket is closed, and the app asks the engine as it did before there was a second process."""
    threading.Thread(target=_keep_running, args=(sock,), name="pages-process", daemon=True).start()


def _command() -> list[str]:
    return [sys.executable, *([] if getattr(sys, "frozen", False) else ["-m", "mediamind"]), "--pages"]


def _keep_running(sock: socket.socket) -> None:
    from mediamind.core import foreground, whos_who_cache

    failed = 0
    while failed < _TRIES:
        started = time.monotonic()
        code: int | None = None
        try:
            windows = sys.platform == "win32"
            # Not the engine's lower priority: this is what the user is waiting for.
            how = ({"creationflags": subprocess.NORMAL_PRIORITY_CLASS | subprocess.CREATE_NO_WINDOW} if windows
                   else {"pass_fds": [sock.fileno()]})
            child = subprocess.Popen(_command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, **how)
            # Its own number, not child.pid: a venv's python.exe starts the real one.
            pid = int(child.stdout.readline())
            handle = base64.b64encode(sock.share(pid)) if windows else str(sock.fileno()).encode()
            child.stdin.write(handle + b"\n")
            child.stdin.flush()
            whos_who_cache.warms_ahead = False  # there, not here
            for line in child.stdout:
                foreground.screen_busy(line.strip() == b"busy")
            code = child.wait()
        except Exception:
            logger.exception("The process that answers the screen could not be started")
        foreground.screen_busy(False)
        whos_who_cache.warms_ahead = True
        failed = failed + 1 if time.monotonic() - started < _QUICK_S else 0
        logger.warning("The process that answers the screen ended (code %s); %s", code,
                       "starting it again" if failed < _TRIES else "the engine answers instead")
        time.sleep(0.5)
    sock.close()


# --- in the process itself ---------------------------------------------------------------------

def take_socket() -> socket.socket:
    """The socket the engine listens on. Afterwards this process lives as long as the engine does."""
    say = os.fdopen(os.dup(1), "wb", buffering=0)
    with open(os.devnull, "w") as devnull:
        os.dup2(devnull.fileno(), 1)  # a stray print must not be taken for "busy"
    say.write(f"{os.getpid()}\n".encode())
    told = sys.stdin.buffer.readline().strip()
    if not told:
        os._exit(0)
    sock = (socket.fromshare(base64.b64decode(told)) if sys.platform == "win32"
            else socket.socket(fileno=int(told)))

    def end_with_the_engine() -> None:
        sys.stdin.buffer.read()
        os._exit(0)

    threading.Thread(target=end_with_the_engine, name="ends-with-engine", daemon=True).start()

    from mediamind.core import foreground

    def tell(busy: bool) -> None:
        try:
            say.write(b"busy\n" if busy else b"idle\n")
        except OSError:
            os._exit(0)

    foreground.tell_when_busy(tell)
    return sock
