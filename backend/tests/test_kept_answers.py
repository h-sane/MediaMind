"""Who's who's answers of the last run, shown first after a start (core/kept_answers.py)."""

from __future__ import annotations

import json
import time

import pytest

from mediamind import cli
from mediamind.core import kept_answers, whos_who_cache as ww
from mediamind.store import unified_views


@pytest.fixture
def ask(monkeypatch):
    monkeypatch.setattr(ww, "reads_unified", lambda: True)
    unified_views.build_index()
    _restart()

    def ask(value, key=("faces",)):
        response = ww.answer("lib", key, lambda: value, ww.plain_json)
        return json.loads(response.body), kept_answers.KEPT_HEADER in response.headers

    yield ask
    _restart()


def _restart():
    """What a new process starts with: nothing in memory, the files as they are."""
    until = time.monotonic() + 10
    while ww._behind and time.monotonic() < until:
        time.sleep(0.01)
    with ww._lock:
        ww._answers.clear()
        ww._asked.clear()
    kept_answers._seen.clear()


def test_the_first_ask_after_a_start_gets_the_last_answer_and_the_next_a_fresh_one(ask):
    assert ask("old") == ("old", False)
    _restart()
    assert ask("new") == ("old", True)
    assert ask("new") == ("new", False)
    _restart()
    assert ask("newer") == ("new", True)  # and the fresh one is what the next start shows


def test_nothing_from_before_a_users_write_is_shown(ask):
    ask("old")
    ww.forget()
    _restart()
    assert ask("new") == ("new", False)


def test_an_answer_read_before_a_write_is_not_kept_after_it(ask):
    def make():
        ww.forget()  # he answers a question while the page is being read
        return "old"

    ww.answer("lib", ("faces",), make, ww.plain_json)
    _restart()
    assert ask("new") == ("new", False)


def test_an_answer_nobody_asks_for_twice_is_not_kept(ask):
    for key in (("people-trees",), ("pending", True)):
        ask("old", key)
        _restart()
        assert ask("new", key) == ("new", False)


def test_what_the_watcher_did_leaves_the_last_answer_to_show_first(ask):
    ask("old")
    ww.forget(by_watcher=True)
    assert ask("new") == ("old", True)  # at once, marked so the page asks again
    assert ask("new") == ("new", False)  # and that ask has what arrived
    ww.forget(by_watcher=True)
    _restart()
    assert ask("newer") == ("new", True)


def test_an_answer_the_page_never_asks_again_is_not_shown_old(ask):
    ask("old", ("people-trees",))
    ww.forget(by_watcher=True)
    assert ask("new", ("people-trees",)) == ("new", False)


def test_a_users_write_after_the_watchers_shows_nothing_old(ask):
    ask("old")
    ww.forget(by_watcher=True)
    ww.forget()
    assert ask("new") == ("new", False)


def test_a_command_voids_what_was_kept(ask, monkeypatch):
    ask("old")
    monkeypatch.setattr(cli, "build_parser", lambda: type("P", (), {
        "parse_args": lambda self, argv: type("A", (), {"func": lambda self, args: 0})()})())
    assert cli.main([]) == 0
    _restart()
    assert ask("new") == ("new", False)


@pytest.mark.parametrize("change", ["code", "folders", "cut off"])
def test_an_answer_that_may_not_fit_any_more_is_not_shown(ask, monkeypatch, change):
    ask("old")
    _restart()
    if change == "code":
        monkeypatch.setattr(kept_answers, "code_version", lambda: 1)
    elif change == "folders":
        monkeypatch.setattr(ww, "_mtime", lambda path: 1)
    else:
        (kept,) = kept_answers._folder().glob("*.answer")
        kept.write_bytes(kept.read_bytes()[:-1])
    assert ask("new") == ("new", False)
