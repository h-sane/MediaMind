"""Who's who answers kept ready until the index changes (docs/WHOS_WHO_SPEED.md).

Opening Who's who asks the engine a dozen questions at once (faces, people, review, copies, group
pictures, ready to move...). Each one reads the whole folder's index, and when they ran side by
side they slowed each other down many times over: Python runs one of them at a time and every
row SQLite hands back passes that turn around (20,000 files: 9 s one after another, 60 s at once).

So here:
  - one answer is worked out at a time, in the app's one queue for heavy reads (core/foreground),
    which is as fast as side by side could ever be, and what is on screen goes first;
  - an answer is kept, as the bytes sent, until the index changes: `PRAGMA data_version` on one
    kept connection (store/unified_views.index_version) changes whenever anything commits, a
    scan, a sort, the watcher or another program; the folder list (role, kind) by its file time;
    and any write request through the engine drops them all at once (`forget`, api/app.py);
  - `memo` keeps what several answers read (examples, named files) for the same moment of the
    index, so working them out one after another reads it once;
  - a memo asked for with `warm=True` (every named example of the app, behind "Or is it one of
    them?") is worked out again in the background right after a write through the engine, while
    the user looks at the next question, instead of when they ask for it;
  - each answer is also kept on disk (core/kept_answers.py): after a start the first ask gets the
    last run's at once, marked so the page asks again, and that ask gets a fresh one;
  - the answers asked for in the last ten minutes are worked out again in the background once
    writes stop for a few seconds, so going back to the page after answering questions, naming
    someone or a sort finds it ready.

Only on the one index: with per-folder indexes there is no single number that says one changed,
and each answer is worked out every time as before.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

from fastapi import Response

from mediamind.config import app_data_dir
from mediamind.core import foreground, kept_answers, marks
from mediamind.core.libraries import REGISTRY_FILENAME
from mediamind.store import unified_views
from mediamind.store.db import reads_unified

_lock = threading.Lock()  # guards the dicts below; never held while working something out
_ON_SCREEN = {"faces", "people", "pending"}  # what Who's who shows first; the rest follows
# Kept on disk for the next start: only what Who's who asks for again when told it got an old one.
_KEPT = _ON_SCREEN | {"names", "groups", "ready", "no-faces", "role", "stats"}
_answers: dict[tuple, tuple[tuple, bytes, str]] = {}  # key -> (stamp, body, media type)
_memos: dict[tuple, tuple[tuple, Any]] = {}
_epoch = 0  # the user wrote something: what was kept may be wrong, and goes
_watched = 0  # the watcher took something in: what was kept is only behind, and may show once more
_opened: dict[str, float] = {}  # library id -> when Who's who last asked about it
_warm: dict[tuple, tuple[Callable[[], Any], float]] = {}  # memo name -> (make, when last asked)
_warm_timer: threading.Timer | None = None
_last: dict[tuple, Any] = {}  # memo name -> its newest value, kept past forget (see `memo`'s stale_ok)
_behind: set[tuple] = set()  # answers being worked out again behind one already shown
_making: set[tuple] = set()  # memos being worked out right now
_memo_locks: dict[tuple, threading.Lock] = {}  # one memo worked out at a time, each on its own
_asked: dict[tuple, tuple[Callable[[], Any], Callable[[Any], bytes], str, float, int]] = {}
#   answer key -> (make, dump, media type, when last asked, folder list's file time then)
_page_timer: threading.Timer | None = None
_warming = threading.Lock()  # the page's answers are warmed by one thread, not one per write
WARM_DELAY_S = 0.2  # a write's two forgets (before and after) start one warm-up
WARM_FOR_S = 600.0  # memos nobody asked for in this long are not warmed
PAGE_QUIET_S = 3.0  # answers are worked out again once no write came for this long

logger = logging.getLogger(__name__)


def forget(by_watcher: bool = False) -> None:
    """Something was written through the engine: every answer is worked out afresh. `by_watcher`:
    nobody asked for it, so the page's answers may still be shown once, marked so that it asks again
    (`answer`): a folder files keep arriving in would otherwise never show a page without a wait."""
    global _epoch, _watched
    with _lock:
        if by_watcher:
            _watched += 1
        else:
            _epoch += 1
    if by_watcher:
        marks.bump(marks.ARRIVED)
    else:
        kept_answers.drop()
        with _lock:
            _answers.clear()
    _warm_again()


def follow_marks(every: float = 0.3) -> None:
    """In a process that only answers (api/pages.py): the engine's writes and the command line's are
    seen by `stamp` at once, and here what they made old is worked out again before it is asked for."""
    def run() -> None:
        seen = marks.at(marks.WRITTEN), marks.at(marks.ARRIVED)
        while True:
            time.sleep(every)
            now = marks.at(marks.WRITTEN), marks.at(marks.ARRIVED)
            if now != seen:
                seen = now
                _warm_again()

    threading.Thread(target=run, name="follow-marks", daemon=True).start()


warms_ahead = True  # off in the engine while the process that answers the screen does it


def _warm_again() -> None:
    global _warm_timer
    with _lock:
        _memos.clear()
        if not warms_ahead:
            return
        cut = time.monotonic() - WARM_FOR_S
        wanted = any(at >= cut for _, at in _warm.values())
        if _warm_timer is not None:
            _warm_timer.cancel()
            _warm_timer = None
        if wanted and reads_unified():
            _warm_timer = threading.Timer(WARM_DELAY_S, _warm_up, args=(str(app_data_dir()),))
            _warm_timer.daemon = True
            _warm_timer.start()
    _schedule_answers()


def _schedule_answers() -> None:
    """The page's answers asked for lately are worked out again once writes stop for
    PAGE_QUIET_S: while the user answers question after question nothing competes with them, and
    the page they go back to is ready instead of taking seconds."""
    global _page_timer
    if not warms_ahead:
        return
    with _lock:
        cut = time.monotonic() - WARM_FOR_S
        wanted = any(at >= cut for *_, at, _ in _asked.values())
        if _page_timer is not None:
            _page_timer.cancel()
            _page_timer = None
        if wanted and reads_unified():
            _page_timer = threading.Timer(PAGE_QUIET_S, _warm_answers, args=(str(app_data_dir()),))
            _page_timer.daemon = True
            _page_timer.start()


def _warm_answers(data: str) -> None:
    if not _warming.acquire(blocking=False):  # the one under way sees the write and stops; try again after it
        _schedule_answers()
        return
    try:
        _warm_each_answer(data)
    finally:
        _warming.release()


def _warm_each_answer(data: str) -> None:
    epoch = _written()
    with _lock:
        cut = time.monotonic() - WARM_FOR_S
        recipes = [(key, r) for key, r in _asked.items() if r[3] >= cut]
    folders = _mtime(app_data_dir() / REGISTRY_FILENAME)
    for key, (make, dump, media_type, _, folders_then) in recipes:
        if _written() != epoch:  # another write: its own warm-up follows
            return
        if str(app_data_dir()) != data:  # another data folder since (tests switch between them)
            return
        if folders_then != folders:  # a folder added, moved or removed: asked again, made again
            with _lock:
                _asked.pop(key, None)
            continue
        try:
            with foreground.behind_pages():
                _work_out(key, make, dump, media_type)
        except Exception:  # a folder removed, the index busy: the next ask works it out
            logger.debug("warming %s failed", key, exc_info=True)


def _warm_up(data: str) -> None:
    cut = time.monotonic() - WARM_FOR_S
    with _lock:
        recipes = [(name, make) for name, (make, at) in _warm.items() if at >= cut]
    for name, make in recipes:
        if str(app_data_dir()) != data:  # another data folder since (tests switch between them)
            return
        try:
            with foreground.behind_pages():
                memo(name, make)
        except Exception:  # a folder removed, the index busy: the next ask works it out
            logger.debug("warming %s failed", name, exc_info=True)


def _mtime(path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def _written() -> tuple[int, int]:
    return _epoch, marks.at(marks.WRITTEN)


def stamp() -> tuple | None:
    """The moment of the index an answer belongs to; None when answers are not kept."""
    if not reads_unified():
        return None
    data = app_data_dir()
    with _lock:
        epoch, watched = _epoch, _watched
    return (str(data), unified_views.index_version(), _mtime(data / REGISTRY_FILENAME),
            (epoch, marks.at(marks.WRITTEN)), (watched, marks.at(marks.ARRIVED)))


def memo(name: tuple, make: Callable[[], Any], warm: bool = False, stale_ok: bool = False) -> Any:
    """What `make` returns, kept for this moment of the index. Only for reads made on a fresh
    connection (a route's), never inside a write: the number changes only once a write is
    committed, so a connection in the middle of one would get what it read before. `warm`: `make`
    opens its own connections, and is worked out again in the background after a write.
    `stale_ok`: the value before the last change is good enough, so a change never makes the
    caller wait: it gets that value and the new one is worked out in the background (one or two
    answers behind at most; what "Or is it one of them?" used to see anyway, as the client asks
    about the next face while the answer to this one is still being written)."""
    now = stamp()
    if now is None:
        return make()
    if warm:
        with _lock:
            _warm[name] = (make, time.monotonic())
    with _lock:
        hit = _memos.get(name)
        fresh = hit is not None and hit[0] == now
        stale = None if fresh or not stale_ok or name not in _last else _last[name]
        start = stale is not None and name not in _making
        if start:
            _making.add(name)  # so only one worker starts
    if fresh:
        return hit[1]
    if stale is not None:
        if start:
            threading.Thread(target=_remake, args=(name, make), daemon=True).start()
        return stale
    with _lock:
        own = _memo_locks.setdefault(name, threading.Lock())
    # Its own lock, not the answers' one: a memo warming in the background must not hold up
    # another question (the next face's closest people) behind it.
    with own:
        with _lock:
            hit = _memos.get(name)
        if hit is not None and hit[0] == stamp():
            return hit[1]
        with _lock:
            _making.add(name)
        try:
            value = make()
        finally:
            with _lock:
                _making.discard(name)
        with _lock:
            _memos[name] = (now, value)
            _last[name] = value
        return value


def _remake(name: tuple, make: Callable[[], Any]) -> None:
    with _lock:
        _making.discard(name)
    try:
        memo(name, make)
    except Exception:
        logger.debug("working out %s failed", name, exc_info=True)


def examples(conn, library_id: str, provider_id: str) -> list:
    """This folder's examples (teach.library_examples), read once for a moment of the index: faces,
    people and the folder's role all ask for them. Only on a read connection (see `memo`)."""
    from mediamind.core.faces import teach

    return memo(("examples", library_id, provider_id), lambda: teach.library_examples(conn, provider_id))


def answer(library_id: str, key: tuple, make: Callable[[], Any], dump: Callable[[Any], bytes],
           media_type: str = "application/json") -> Response:
    """The answer to one of Who's who's questions: the kept one if the index hasn't changed since,
    else `make()` turned into bytes by `dump`, worked out one at a time and kept."""
    full = (library_id, *key)
    with _lock:
        _opened[library_id] = time.monotonic()
    now = stamp()
    if now is not None:
        with _lock:
            _asked[full] = (make, dump, media_type, time.monotonic(), now[2])
            hit = _answers.get(full)
        if hit is not None and hit[0] == now:
            return Response(content=hit[1], media_type=hit[2])
        if hit is not None and _only_index_moved(hit[0], now):
            if hit[0][4] == now[4]:
                # Something in the background committed (a watched file, video prints). The user's
                # own writes and finished jobs drop the answers (`forget`), so this one is good
                # enough to show at once; the new one is worked out behind it for the next ask.
                _work_out_behind(full, make, dump, media_type)
                return Response(content=hit[1], media_type=hit[2])
            if full[1] in _ON_SCREEN and _for_next_start(full):
                # Only what the page opens on, which it asks for again when marked; the rest is
                # asked for one by one too (another folder picked), where an old one would stay.
                # A watcher job has finished since: shown once, marked, so the page asks again,
                # and gone, so that ask gets the new files.
                with _lock:
                    _answers.pop(full, None)
                return Response(content=hit[1], media_type=hit[2], headers={kept_answers.KEPT_HEADER: "1"})
        kept = kept_answers.load(full, now[2]) if hit is None and _for_next_start(full) else None
        if kept is not None:
            _work_out_behind(full, make, dump, media_type)
            return Response(content=kept[0], media_type=kept[1], headers={kept_answers.KEPT_HEADER: "1"})
    body, media_type = _work_out(full, make, dump, media_type)
    return Response(content=body, media_type=media_type)


def _for_next_start(full: tuple) -> bool:
    # Suggestions asks only about what arrived, and never twice.
    return full[1] in _KEPT and full[1:] != ("pending", True)


def _only_index_moved(then: tuple, now: tuple) -> bool:
    return then[0] == now[0] and then[2:4] == now[2:4]


def _work_out_behind(full: tuple, make: Callable[[], Any], dump: Callable[[Any], bytes], media_type: str) -> None:
    with _lock:
        if full in _behind:
            return
        _behind.add(full)

    def run() -> None:
        try:
            with foreground.behind_pages():
                _work_out(full, make, dump, media_type)
        except Exception:  # a folder removed, the index busy: the next ask works it out
            logger.debug("working out %s behind failed", full, exc_info=True)
        finally:
            with _lock:
                _behind.discard(full)

    threading.Thread(target=run, name="whos-who-behind", daemon=True).start()


def _work_out(full: tuple, make: Callable[[], Any], dump: Callable[[Any], bytes],
              media_type: str) -> tuple[bytes, str]:
    with foreground.turn(foreground.ON_SCREEN if full[1] in _ON_SCREEN else foreground.REST):
        # Another request (or the warm-up) may have worked it out while this one waited.
        now = stamp()
        if now is not None:
            with _lock:
                hit = _answers.get(full)
            if hit is not None and hit[0] == now:
                return hit[1], hit[2]
        body = dump(make())
        if now is not None:
            with _lock:
                _answers[full] = (now, body, media_type)
    if now is not None and _for_next_start(full):
        kept_answers.save(full, now[2], body, media_type, lambda: _written() == now[3])
    return body, media_type


def recently_opened(within_s: float) -> list[str]:
    """Folders Who's who asked about in the last `within_s` seconds."""
    cut = time.monotonic() - within_s
    with _lock:
        return [lib for lib, at in _opened.items() if at >= cut]


def model_json(tp) -> Callable[[Any], bytes]:
    """Bytes as FastAPI sends a route's `response_model`."""
    from pydantic import TypeAdapter

    adapter = TypeAdapter(tp)
    return lambda value: adapter.dump_json(value)


def plain_json(value: Any) -> bytes:
    """Bytes as FastAPI sends a route's dict or list (JSONResponse). FastAPI first walks every
    value through `jsonable_encoder` (a second for the 300,000 values of Group pictures at 20,000
    files); plain values come out of it as they went in, so only what `json` can't write (a
    path, a date, a set) is handed to it."""
    import json

    from fastapi.encoders import jsonable_encoder

    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"),
                      default=jsonable_encoder).encode("utf-8")
