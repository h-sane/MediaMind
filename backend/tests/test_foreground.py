"""The queue for heavy reads (core/foreground.py): what is on screen goes first, background last."""

from __future__ import annotations

import threading
import time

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
