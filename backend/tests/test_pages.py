"""The second process that answers what is on screen (api/pages.py), and the marks between processes."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from mediamind.api import pages
from mediamind.core import foreground, kept_answers, marks, whos_who_cache

REPO = Path(__file__).parents[2]
APP = REPO / "winui-frontend/Files/src/Files.App"


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    return tmp_path / "data"


def test_only_questions_are_answered():
    for path in ("/v1/libraries/a/teach/faces/12/frame", "/v1/libraries/a/faces/3/thumbnail", "/v1/libraries/a/pending",
                 "/v1/libraries/a/teach/people", "/v1/fs/thumbnail", "/v1/health", "/v1/libraries", "/v1/libraries/watch",
                 "/v1/people-trees", "/v1/libraries/a/files/thumbnail", "/v1/people-view/persons/a/7/thumbnail",
                 "/v1/people-view/group-folders", "/v1/inbox/copies/3/thumbnail", "/v1/libraries/a/persons/7/media"):
        assert pages.PAGES.fullmatch(path), path
    for path in ("/v1/libraries/a/teach/examples", "/v1/libraries/a/files/forget-missing",
                 "/v1/libraries/a/persons/7/materialize/preview", "/v1/libraries/a/scans/running",
                 "/v1/notices", "/v1/downloading", "/v1/jobs/a", "/v1/libraries/a/teach/people/4/membership"):
        assert not pages.PAGES.fullmatch(path), path


def test_the_app_asks_the_same_questions_there():
    source = (APP / "Services/MediaMind/PagesHandler.cs").read_text("utf-8-sig")
    theirs = ["".join(re.findall(r'@"([^"]*)"', part.split(")]", 1)[0])) for part in source.split("GeneratedRegex(")[1:]]
    assert theirs == ["^" + pages.PAGES.pattern + "$", "^" + pages.ANSWERS.pattern + "$"]


def test_answers_that_only_write_the_index_are_given_there_and_nothing_that_touches_a_file():
    for method, rest in (("POST", "teach/examples"), ("POST", "teach/examples/remove"), ("POST", "pending/decisions"),
                         ("PATCH", "faces/12/person"), ("PUT", "teach/people/4/membership"), ("GET", "duplicates")):
        assert pages.answered_here(method, f"/v1/libraries/a/{rest}"), rest
    for method, rest in (("POST", "inbox/move"), ("POST", "duplicates/sets/remove"), ("POST", "teach/apply-job"),
                         ("POST", "teach/people/4/move"), ("POST", "scans"), ("POST", "copies/resolve"),
                         ("POST", "teach/faces"), ("DELETE", "duplicates/dismissals")):
        assert not pages.answered_here(method, f"/v1/libraries/a/{rest}"), rest


def test_the_screen_process_knows_when_files_are_moved_and_tells_suggestions_what_was_answered(data):
    marks.bump(marks.MOVING)
    assert marks.at(marks.MOVING) > 0
    marks.drop(marks.MOVING)
    assert marks.at(marks.MOVING) == 0
    marks.bump(marks.NOTICES + "a")
    assert marks.names(marks.NOTICES) == [marks.NOTICES + "a"]


def test_a_write_in_one_process_makes_the_other_ones_answers_old(data):
    seen = whos_who_cache._written()
    kept_answers.drop()  # what the engine and the command line call; the count in memory stays as it is
    assert whos_who_cache._written() != seen
    first = marks.at(marks.WRITTEN)
    marks.bump(marks.WRITTEN)
    assert marks.at(marks.WRITTEN) != first


def test_background_work_waits_for_the_other_process_too():
    foreground.screen_busy(True)
    try:
        started = time.monotonic()
        foreground.wait_for_pages(0.2)
        assert time.monotonic() - started >= 0.15  # Windows' clock moves in steps of 16 ms
    finally:
        foreground.screen_busy(False)


def test_waiting_long_lets_one_more_in_not_everyone():
    release, inside, most = threading.Event(), [], []

    def read():
        with foreground.turn(longest=0.3):
            inside.append(1)
            most.append(len(inside))
            release.wait(5)
            inside.pop()

    threads = [threading.Thread(target=read) for _ in range(6)]
    for t in threads:
        t.start()
    time.sleep(0.5)
    seen = max(most)
    release.set()
    for t in threads:
        t.join(5)
    assert seen <= 2  # the one that hangs and one beside it


def _ask(port: int, path: str, method: str = "GET") -> int:
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method, headers={"X-MediaMind-Token": "t"})
    try:
        with urllib.request.urlopen(request, timeout=30) as reply:
            return reply.status
    except urllib.error.HTTPError as exc:
        return exc.code


def test_it_starts_with_the_engine_answers_and_ends_with_it(data):
    env = os.environ | {"MEDIAMIND_TOKEN": "t", "MEDIAMIND_INDEX": "unified", "PYTHONPATH": str(REPO / "backend/src")}
    env.pop("MEDIAMIND_DEV_RELOAD", None)
    engine = subprocess.Popen([sys.executable, "-m", "mediamind"], env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True)
    try:
        ports = dict(line.strip().split("=") for line in (engine.stdout.readline(), engine.stdout.readline()))
        screen = int(ports["MEDIAMIND_PAGES_PORT"])
        assert _ask(screen, "/v1/health") == 200
        assert _ask(screen, "/v1/notices") == 421
        assert _ask(screen, "/v1/libraries/nope/teach/people") == 404
        assert _ask(int(ports["MEDIAMIND_PORT"]), "/v1/health") == 200
        assert _ask(screen, "/v1/libraries/nope/teach/examples", "POST") in (404, 422)
        assert _ask(screen, "/v1/libraries/nope/inbox/move", "POST") == 421
    finally:
        engine.kill()  # as the app does it; a venv's python.exe takes the real one with it
        engine.wait(10)
    for _ in range(50):
        try:
            _ask(screen, "/v1/health")
        except (urllib.error.URLError, OSError):
            return
        time.sleep(0.1)
    pytest.fail("it outlived the engine")


def test_what_the_engine_changed_is_on_screen_at_once(data, tmp_path):
    """The folder list and whether a folder is watched are answered by the screen process
    (2026-12-27), while the engine is the one that changes them."""
    folder = tmp_path / "ALBUM"
    folder.mkdir()
    env = dict(os.environ, MEDIAMIND_TOKEN="t" * 64, MEDIAMIND_INDEX="unified", PYTHONPATH=str(REPO / "backend/src"))
    engine = subprocess.Popen([sys.executable, "-m", "mediamind"], env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True)
    try:
        ports = dict(line.strip().split("=") for line in (engine.stdout.readline(), engine.stdout.readline()))
        there, here = int(ports["MEDIAMIND_PORT"]), int(ports["MEDIAMIND_PAGES_PORT"])

        def ask(port: int, method: str, path: str, body: dict | None = None):
            request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method,
                                             data=None if body is None else json.dumps(body).encode(),
                                             headers={"X-MediaMind-Token": "t" * 64, "Content-Type": "application/json"})
            with urllib.request.urlopen(request, timeout=30) as answer:
                return json.load(answer)

        assert ask(here, "GET", "/v1/libraries") == []
        added = ask(there, "POST", "/v1/libraries", {"path": str(folder)})
        assert [lib["id"] for lib in ask(here, "GET", "/v1/libraries")] == [added["id"]]
        where = "/v1/libraries/watch?library_id=" + added["id"]
        for watched in (True, False, True):
            ask(there, "PUT", "/v1/libraries/watch", {"path": str(folder), "watched": watched})
            assert ask(here, "GET", where)["watched"] is watched
    finally:
        engine.kill()
        engine.wait(10)


def test_every_task_has_a_name_on_screen():
    """The bar once said only "Working": a task the app has no words for."""
    engine = "\n".join(p.read_text("utf-8") for p in (REPO / "backend/src/mediamind").rglob("*.py"))
    types = set(re.findall(r'\.(?:start|run_sync|task)\(\s*[^()]*?(?:\([^()]*\)[^()]*?)?,\s*"([a-z]+(?:-[a-z]+)*)"', engine))
    types |= {"people-move-everywhere", "inbox-move-plan"}
    assert {"ingest", "copies-recheck", "faces", "people-move"} <= types
    source = (APP / "ViewModels/UserControls/MediaMind/ScanActivityViewModel.cs").read_text("utf-8-sig")
    named = set(re.findall(r'"([a-z-]+)"', source.split("string JobTitle(", 1)[1].split("_ =>", 1)[0]))
    assert types - named - {"arrivals", "arrivals-summary"} == set()  # these two have a line of their own
