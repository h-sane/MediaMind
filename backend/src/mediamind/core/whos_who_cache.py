"""Who's who answers kept ready until the index changes (docs/WHOS_WHO_SPEED.md).

Opening Who's who asks the engine a dozen questions at once (faces, people, review, copies, group
pictures, ready to move...). Each one reads the whole folder's index, and when they ran side by
side they slowed each other down many times over: Python runs one of them at a time and every
row SQLite hands back passes that turn around (20,000 files: 9 s one after another, 60 s at once).

So here:
  - one answer is worked out at a time (`_one_at_a_time`), which is as fast as side by side
    could ever be, and much faster than the queue they made;
  - an answer is kept, as the bytes sent, until the index changes: `PRAGMA data_version` on one
    kept connection (store/unified_views.index_version) changes whenever anything commits, a
    scan, a sort, the watcher or another program; the folder list (role, kind) by its file time;
    and any write request through the engine drops them all at once (`forget`, api/app.py);
  - `memo` keeps what several answers read (examples, named files) for the same moment of the
    index, so working them out one after another reads it once.

Only on the one index: with per-folder indexes there is no single number that says one changed,
and each answer is worked out every time as before.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable

from fastapi import Response

from mediamind.config import app_data_dir
from mediamind.core.libraries import REGISTRY_FILENAME
from mediamind.store import unified_views
from mediamind.store.db import reads_unified

_lock = threading.Lock()  # guards the dicts below; never held while working something out
_one_at_a_time = threading.RLock()  # an answer may ask for a memo, on the same thread
_answers: dict[tuple, tuple[tuple, bytes, str]] = {}  # key -> (stamp, body, media type)
_memos: dict[tuple, tuple[tuple, Any]] = {}
_epoch = 0
_opened: dict[str, float] = {}  # library id -> when Who's who last asked about it


def forget() -> None:
    """Something was written through the engine: every answer is worked out afresh."""
    global _epoch
    with _lock:
        _epoch += 1
        _answers.clear()
        _memos.clear()


def _mtime(path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def stamp() -> tuple | None:
    """The moment of the index an answer belongs to; None when answers are not kept."""
    if not reads_unified():
        return None
    data = app_data_dir()
    with _lock:
        epoch = _epoch
    return (str(data), unified_views.index_version(), _mtime(data / REGISTRY_FILENAME), epoch)


def memo(name: tuple, make: Callable[[], Any]) -> Any:
    """What `make` returns, kept for this moment of the index. Only for reads made on a fresh
    connection (a route's), never inside a write: the number changes only once a write is
    committed, so a connection in the middle of one would get what it read before."""
    now = stamp()
    if now is None:
        return make()
    with _lock:
        hit = _memos.get(name)
    if hit is not None and hit[0] == now:
        return hit[1]
    with _one_at_a_time:
        with _lock:
            hit = _memos.get(name)
        if hit is not None and hit[0] == stamp():
            return hit[1]
        value = make()
        with _lock:
            _memos[name] = (now, value)
        return value


def examples(conn, library_id: str, provider_id: str) -> list:
    """This folder's examples (teach.library_examples), read once for a moment of the index: faces,
    people and the folder's role all ask for them. Only on a read connection (see `memo`)."""
    from mediamind.core.faces import teach

    return memo(("examples", library_id, provider_id), lambda: teach.library_examples(conn, provider_id))


def answer(library_id: str, key: tuple, make: Callable[[], Any], dump: Callable[[Any], bytes],
           media_type: str = "application/json") -> Response:
    """The answer to one of Who's who's questions: the kept one if the index hasn't changed since,
    else `make()` turned into bytes by `dump`, worked out one at a time and kept."""
    with _lock:
        _opened[library_id] = time.monotonic()
    full = (library_id, *key)
    now = stamp()
    if now is not None:
        with _lock:
            hit = _answers.get(full)
        if hit is not None and hit[0] == now:
            return Response(content=hit[1], media_type=hit[2])
    with _one_at_a_time:
        # Another request may have worked it out while this one waited.
        now = stamp()
        if now is not None:
            with _lock:
                hit = _answers.get(full)
            if hit is not None and hit[0] == now:
                return Response(content=hit[1], media_type=hit[2])
        body = dump(make())
        if now is not None:
            with _lock:
                _answers[full] = (now, body, media_type)
    return Response(content=body, media_type=media_type)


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
    """Bytes as FastAPI sends a route's dict or list (JSONResponse)."""
    import json

    from fastapi.encoders import jsonable_encoder

    return json.dumps(jsonable_encoder(value), ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")
