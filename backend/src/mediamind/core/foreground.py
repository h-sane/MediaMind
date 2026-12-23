"""One queue for the heavy reads of the index: what the user is looking at first, the rest of the
page next, background reading last (Suggestions, answers worked out again, the People page's next
snapshot).

Python runs one thread at a time and SQLite lets go of its turn at every row, so reads side by
side do not share the time, they multiply it: the faces, people and questions of Who's who take
2.6 s one after another and took 16 to 50 s beside eight folders being read for Suggestions
(2026-12-20)."""

from __future__ import annotations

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

# Asked over and over by the app, on screen or not: they are not a page the user waits for.
_POLLS = ("/v1/notices", "/v1/health")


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


@contextlib.contextmanager
def turn(who: int = REST, longest: float = LONGEST_WAIT_S) -> Iterator[None]:
    """Run one heavy read on its own. Take it before any lock another reader may hold."""
    global _taken
    if getattr(_mine, "held", False):  # a read that asks for another one on its own thread
        yield
        return
    me = (who, next(_numbers))
    since = time.monotonic()
    with _turn:
        heapq.heappush(_waiting, me)
        _turn.wait_for(lambda: _taken == 0 and _waiting[0] == me, longest)
        _waiting.remove(me)
        heapq.heapify(_waiting)
        _taken += 1
    if (total := waited.get()) is not None:
        total[0] += time.monotonic() - since
    _mine.held = True
    try:
        yield
    finally:
        _mine.held = False
        with _turn:
            _taken -= 1
            _turn.notify_all()


def wait_for_pages(longest: float = LONGEST_BEHIND_PAGES_S) -> None:
    """Before background reading that also lists a drive, which must never hold a turn."""
    _idle.wait(longest)


@contextlib.contextmanager
def behind_pages(longest: float = LONGEST_BEHIND_PAGES_S) -> Iterator[None]:
    """One piece of background reading: not while a page is being answered, and last in the queue.
    It starts anyway after `longest` seconds, so pages asked for without a pause only slow it."""
    until = time.monotonic() + longest
    _idle.wait(longest)
    with turn(BACKGROUND, max(0.0, until - time.monotonic())):
        yield
