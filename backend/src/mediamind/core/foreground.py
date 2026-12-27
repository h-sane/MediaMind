"""One queue for the heavy reads of the index: what the user is looking at first, the rest of the
page next, background reading last (Suggestions, answers worked out again, the People page's next
snapshot).

Python runs one thread at a time and SQLite lets go of its turn at every row, so reads side by
side do not share the time, they multiply it: the faces, people and questions of Who's who take
2.6 s one after another and took 16 to 50 s beside eight folders being read for Suggestions
(2026-12-20)."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import heapq
import itertools
import threading
import time
from collections.abc import Iterator

ON_SCREEN, REST, BACKGROUND = range(3)

# Nobody waits longer than this for a turn: a read stuck on a drive that hangs must not hold the
# others up. They then run side by side, which is slow but right.
LONGEST_WAIT_S = 10.0
LONGEST_BEHIND_PAGES_S = 20.0
LONGEST_BEHIND_A_READ_S = 2.0

_turn = threading.Condition()
_waiting: list[tuple[int, int]] = []
_numbers = itertools.count()
_taken = 0
_mine = threading.local()

# Seconds the request being answered spent waiting for its turn, for the "slow request" line.
# A one-item list, so a worker thread (which gets a copy of the context) adds to the same number.
waited: contextvars.ContextVar[list[float] | None] = contextvars.ContextVar("waited", default=None)

_open = 0  # page requests being answered; only the event loop changes it
_idle = threading.Event()
_idle.set()
_screen_idle = threading.Event()  # the same, for the process that answers what is on screen (api/pages.py)
_screen_idle.set()
_moved = 0.0  # when the queue last moved on

# Asked over and over by the app, on screen or not: they are not a page the user waits for.
_POLLS = ("/v1/notices", "/v1/health")


class _Work:
    """A page's read, or an answer of the user, while it runs. Who waits for it is woken, never asks
    again and again: on Windows a sleep shorter than a clock tick (15 ms) ends at once, and the event
    loop then spins and takes the very time the read needs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._over = False
        self._waiting: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []

    def tell(self, loop: asyncio.AbstractEventLoop, over: asyncio.Event) -> None:
        with self._lock:
            if not self._over:
                self._waiting.append((loop, over))
                return
        over.set()

    def end(self) -> None:
        with self._lock:
            self._over = True
        for loop, over in self._waiting:
            with contextlib.suppress(RuntimeError):  # that loop is closed: the engine is ending
                loop.call_soon_threadsafe(over.set)


_running: set[_Work] = set()  # the page's reads and the user's answers being worked on now


def is_page(path: str) -> bool:
    return not path.startswith(_POLLS) and "/scans/" not in path


def opened() -> None:
    global _open
    _open += 1
    _idle.clear()


def closed() -> None:
    global _open
    _open -= 1
    if _open <= 0:
        _idle.set()


def is_picture(path: str) -> bool:
    return path.endswith("/thumbnail")


async def after_this_read(longest: float = LONGEST_BEHIND_A_READ_S) -> None:
    """Before a small picture is answered: let the read that is running finish. Every row it reads
    waits for whoever else runs Python, so eight pictures at a time made a read of 0.3 s take 19 s.
    Only this read, not the next one: the pictures of a page appear while the rest of it loads.
    The same for an answer of the user (a name, a No) that is being written."""
    now = tuple(_running)
    if not now:
        return

    async def all_over() -> None:
        for work in now:
            over = asyncio.Event()
            work.tell(asyncio.get_running_loop(), over)
            await over.wait()

    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(all_over(), longest)


@contextlib.contextmanager
def before_pictures() -> Iterator[None]:
    """Small pictures asked for from here on wait for this to end."""
    work = _Work()
    _running.add(work)
    try:
        yield
    finally:
        _running.discard(work)
        work.end()


def screen_busy(busy: bool) -> None:
    """Told by the process that answers what is on screen: background work waits for it too."""
    _screen_idle.clear() if busy else _screen_idle.set()


def tell_when_busy(tell) -> None:
    """Calls `tell(True)` when a page starts to wait for an answer and `tell(False)` when none does, on
    a thread of its own: a reader that is slow to listen never holds up an answer."""
    def run() -> None:
        said = False
        while True:
            busy = not _idle.is_set()
            if busy != said:
                said = busy
                tell(busy)
            time.sleep(0.02)

    threading.Thread(target=run, name="tell-when-busy", daemon=True).start()


def _wait_idle(longest: float) -> None:
    until = time.monotonic() + longest
    for idle in (_idle, _screen_idle):
        idle.wait(max(0.0, until - time.monotonic()))


@contextlib.contextmanager
def turn(who: int = REST, longest: float = LONGEST_WAIT_S) -> Iterator[None]:
    """Run one heavy read on its own. Take it before any lock another reader may hold. `longest` counts
    from when the queue last moved: only a read that hangs lets the next one start beside it, and
    then one, never everyone who has waited that long at once."""
    global _taken, _moved
    if getattr(_mine, "held", False):  # a read that asks for another one on its own thread
        yield
        return
    me = (who, next(_numbers))
    since = time.monotonic()
    with _turn:
        heapq.heappush(_waiting, me)
        while _taken or _waiting[0] != me:
            left = longest - (time.monotonic() - max(since, _moved))
            if left <= 0:
                break
            _turn.wait(left)
        _waiting.remove(me)
        heapq.heapify(_waiting)
        _taken += 1
        _moved = time.monotonic()
    if (total := waited.get()) is not None:
        total[0] += time.monotonic() - since
    _mine.held = True
    try:
        with contextlib.nullcontext() if who == BACKGROUND else before_pictures():
            yield
    finally:
        _mine.held = False
        with _turn:
            _taken -= 1
            _moved = time.monotonic()
            _turn.notify_all()


def wait_for_pages(longest: float = LONGEST_BEHIND_PAGES_S) -> None:
    """Before background reading that also lists a drive, which must never hold a turn."""
    _wait_idle(longest)


@contextlib.contextmanager
def behind_pages(longest: float = LONGEST_BEHIND_PAGES_S) -> Iterator[None]:
    """One piece of background reading: not while a page is being answered, and last in the queue.
    It starts anyway after `longest` seconds, so pages asked for without a pause only slow it."""
    until = time.monotonic() + longest
    _wait_idle(longest)
    with turn(BACKGROUND, max(0.0, until - time.monotonic())):
        yield
