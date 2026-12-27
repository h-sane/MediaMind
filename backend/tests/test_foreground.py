"""The queue for heavy reads (core/foreground.py): what is on screen goes first, background last."""

from __future__ import annotations

import asyncio
import threading
import time

from mediamind.api import pages
from mediamind.core import foreground


def test_what_is_on_screen_goes_first_and_background_last():
    order: list[str] = []
    holding, let_go = threading.Event(), threading.Event()

    def holder():
        with foreground.turn():
            holding.set()
            let_go.wait(5)

    def reader(name: str, how):
        with how:
            order.append(name)

    threads = [threading.Thread(target=holder)]
    threads[0].start()
    holding.wait(5)
    for name, how in (("suggestions", foreground.behind_pages()), ("counts", foreground.turn(foreground.REST)),
                      ("faces", foreground.turn(foreground.ON_SCREEN))):
        threads.append(threading.Thread(target=reader, args=(name, how)))
        threads[-1].start()
        time.sleep(0.05)  # they ask in the wrong order
    let_go.set()
    for t in threads:
        t.join(5)
    assert order == ["faces", "counts", "suggestions"]


def test_background_waits_for_the_page_but_not_for_ever():
    foreground.opened()
    try:
        started = time.monotonic()
        with foreground.behind_pages(0.2):
            assert time.monotonic() - started >= 0.15  # Windows' clock moves in steps of 16 ms
    finally:
        foreground.closed()
    started = time.monotonic()
    with foreground.behind_pages(5):
        assert time.monotonic() - started < 1


def test_a_read_that_hangs_holds_the_others_up_only_so_long():
    let_go, holding = threading.Event(), threading.Event()

    def hang():
        with foreground.turn():
            holding.set()
            let_go.wait(5)

    t = threading.Thread(target=hang)
    t.start()
    holding.wait(5)
    with foreground.turn(longest=0.1):
        with foreground.turn():  # asking again on the same thread never waits
            pass
    let_go.set()
    t.join(5)
    assert foreground._taken == 0 and not foreground._waiting


def test_the_time_waited_for_a_turn_is_counted():
    total = [0.0]
    held = threading.Event()

    def holder():
        with foreground.turn():
            held.set()
            time.sleep(0.2)

    thread = threading.Thread(target=holder)
    thread.start()
    held.wait(5)
    token = foreground.waited.set(total)
    try:
        with foreground.turn():
            pass
    finally:
        foreground.waited.reset(token)
        thread.join()
    assert total[0] >= 0.1


def test_a_picture_lets_the_read_that_is_running_finish_and_then_goes():
    """Beside eight picture requests a 0.3 s read of Who's who took 19 s: the read hands Python's
    lock back at every row, and each picture takes its share of it."""
    holding, let_go = threading.Event(), threading.Event()

    def read():
        with foreground.turn():
            holding.set()
            let_go.wait(5)

    def waits(longest: float = 5) -> float:
        started = time.monotonic()
        asyncio.run(foreground.after_this_read(longest))
        return time.monotonic() - started

    assert waits() < 0.1  # nothing is being read
    t = threading.Thread(target=read)
    t.start()
    holding.wait(5)
    try:
        assert 0.15 <= waits(0.2) < 2  # a read that hangs does not keep the pictures away
        threading.Timer(0.2, let_go.set).start()
        assert 0.1 <= waits() < 2
    finally:
        let_go.set()
        t.join(5)


def test_a_picture_waits_for_one_read_not_for_all_of_them():
    async def ask() -> float:
        with foreground.turn():
            waiting = asyncio.ensure_future(foreground.after_this_read(5))
            await asyncio.sleep(0.05)
        with foreground.turn():  # the next read starts at once
            started = time.monotonic()
            await waiting
            return time.monotonic() - started

    assert asyncio.run(ask()) < 1


def test_a_picture_lets_an_answer_be_written_first():
    async def ask() -> bool:
        with foreground.before_pictures():
            waiting = asyncio.ensure_future(foreground.after_this_read(5))
            await asyncio.sleep(0.05)
            waited = not waiting.done()
        await asyncio.wait_for(waiting, 1)
        return waited

    assert asyncio.run(ask())
    assert pages.is_answer("POST", "/v1/libraries/abc/teach/examples")
    assert not pages.is_answer("GET", "/v1/libraries/abc/teach/faces")  # a read takes a turn instead
    assert not pages.is_answer("POST", "/v1/libraries/abc/inbox/move")  # touches files: may take long


def test_only_pictures_step_aside():
    assert foreground.is_picture("/v1/libraries/abc/faces/12/thumbnail")
    assert foreground.is_picture("/v1/fs/thumbnail")
    assert foreground.is_picture("/v1/people-view/persons/abc/4/thumbnail")
    assert not foreground.is_picture("/v1/libraries/abc/teach/faces")
    assert not foreground.is_picture("/v1/libraries/abc/teach/faces/12/frame")  # the one large picture on screen


def test_waiting_pictures_do_not_keep_the_event_loop_busy():
    """They asked every 10 ms if the read was over; on Windows that is no wait at all, and the
    first opening of Who's who went from 8 to 13 s."""
    async def ask() -> int:
        loop, turns = asyncio.get_running_loop(), 0
        once = loop._run_once

        def counted():
            nonlocal turns
            turns += 1
            once()

        with foreground.before_pictures():
            waiting = [asyncio.ensure_future(foreground.after_this_read(5)) for _ in range(20)]
            await asyncio.sleep(0.05)
            loop._run_once = counted
            await asyncio.sleep(0.4)
            seen = turns
            del loop._run_once
        await asyncio.gather(*waiting)
        return seen

    assert asyncio.run(ask()) < 5
