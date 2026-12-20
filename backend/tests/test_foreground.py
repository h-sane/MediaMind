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
            assert time.monotonic() - started >= 0.19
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
