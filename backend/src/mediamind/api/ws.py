"""WebSocket progress channel: WS /v1/progress

All job progress is broadcast here. Clients subscribe once and filter by
job_id. A single global endpoint avoids per-job connect-race problems.

Auth: BaseHTTPMiddleware only intercepts HTTP scopes, not WebSocket upgrades,
and the browser WebSocket API cannot send custom headers. We therefore validate
the session token from the `token` query parameter using hmac.compare_digest
(token-in-URL is acceptable here: loopback-only, no intermediaries, and uvicorn
access logs are local-only).
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging

from fastapi import WebSocket, WebSocketDisconnect

from mediamind.api.models import job_snapshot
from mediamind.core.jobs import Job, JobManager


def _job_to_msg(job: Job) -> str:
    # msg_type: envelope discriminator (avoids collision with job.type)
    return json.dumps({"msg_type": "job", **job_snapshot(job).model_dump()})


def _log_to_msg(record: logging.LogRecord) -> str:
    return json.dumps({
        "msg_type": "log",  # envelope discriminator, sibling to "job" above
        "level": record.levelname,
        "logger": record.name,
        "message": record.getMessage(),
        "ts": record.created,
    })


class ConnectionManager:
    """Manages active WebSocket connections and broadcasts job updates."""

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()

    @property
    def has_clients(self) -> bool:
        return bool(self._clients)

    def broadcast_job(self, job: Job) -> None:
        """Called from the asyncio event loop (via call_soon_threadsafe)."""
        msg = _job_to_msg(job)
        for ws in list(self._clients):
            asyncio.ensure_future(self._send(ws, msg))

    async def _send(self, ws: WebSocket, msg: str) -> None:
        """A client that has gone is dropped here; its next connection starts from a full list."""
        try:
            await ws.send_text(msg)
        except Exception:
            self._clients.discard(ws)

    def broadcast_log(self, record: logging.LogRecord) -> None:
        """Called from the asyncio event loop (via call_soon_threadsafe, see
        logging_setup.WebSocketLogHandler) — feeds the in-app dev log console.
        No-op with zero clients connected, which is the common case (the
        panel is opt-in), so this never does real work unless someone has it
        open."""
        if not self._clients:
            return
        try:
            msg = _log_to_msg(record)
        except Exception:
            return  # never let a malformed log record break logging itself
        for ws in list(self._clients):
            asyncio.ensure_future(self._send(ws, msg))

    async def handle(self, ws: WebSocket, token: str | None, job_manager: JobManager, app_token: str | None) -> None:
        # Validate token before accepting the connection.
        if app_token is not None:
            supplied = token or ""
            if not hmac.compare_digest(supplied, app_token):
                await ws.close(code=4401)
                return

        await ws.accept()
        self._clients.add(ws)
        try:
            # Everything that runs now, so a reconnecting client resyncs: first the ids, for the
            # jobs that ended while it was away, then each job.
            jobs = [j for j in job_manager.active_jobs() if j.shown]
            await ws.send_text(json.dumps({"msg_type": "active", "ids": [j.id for j in jobs]}))
            for job in jobs:
                await ws.send_text(_job_to_msg(job))

            # Keep the socket alive; we push, clients don't send anything.
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            self._clients.discard(ws)
