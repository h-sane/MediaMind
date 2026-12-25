"""The Studio: picture tools that make new files from existing ones (collages, for now)."""

from __future__ import annotations

import logging
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from mediamind.api.models import job_snapshot
from mediamind.core import collage, video_collage

logger = logging.getLogger(__name__)
router = APIRouter()


class CollageIn(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=60)
    layout: str = "row"
    columns: int = Field(default=0, ge=0, le=12)
    border: float = Field(default=0.0, ge=0, le=25)
    background: str = "#FFFFFF"
    fill: bool = True


class CollagePreviewIn(CollageIn):
    max_side: int = Field(default=1200, ge=64, le=4000)


def _inputs(body: CollageIn) -> tuple[list[Path], collage.Spec]:
    paths = [Path(p) for p in body.paths]
    for p in paths:
        if not p.is_absolute() or not p.is_file():
            raise HTTPException(status_code=404, detail=f"{p.name} is not there any more")
    return paths, collage.Spec(body.layout, body.columns, body.border, body.background, body.fill)


@router.post("/studio/collage/preview")
def collage_preview(body: CollagePreviewIn):
    paths, spec = _inputs(body)
    started = time.monotonic()
    try:
        data = collage.jpeg_bytes(collage.render(paths, spec, body.max_side))
    except collage.CollageError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    logger.info("studio: preview of %d pictures (%s) in %.2fs", len(paths), spec.layout, time.monotonic() - started)
    return Response(content=data, media_type="image/jpeg")


@router.post("/studio/collage/video")
def collage_video(body: CollageIn, request: Request):
    """Videos take longer than a request may, so their collage is a job ("studio-collage"); its
    result has the saved `path`. Not queued behind scans: the user is waiting for these few files."""
    paths, spec = _inputs(body)
    try:
        video_collage.check(paths)
    except collage.CollageError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    job = request.app.state.job_manager.start(
        "", "studio-collage", lambda ctx: video_collage.save(paths, spec, ctx), folder=paths[0].parent)
    return job_snapshot(job)


@router.post("/studio/collage/save")
def collage_save(body: CollageIn):
    paths, spec = _inputs(body)
    try:
        target = collage.save(paths, spec)
    except collage.CollageError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except OSError as exc:
        logger.exception("studio: saving a collage next to %s failed", paths[0])
        raise HTTPException(status_code=500, detail=f"Could not save the collage: {exc}") from exc
    return {"path": str(target)}
