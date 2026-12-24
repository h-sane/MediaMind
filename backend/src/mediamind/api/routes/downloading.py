"""GET /v1/downloading: files another program is still writing, in watched and scanned folders.
Nothing reads them until they are whole (core/downloading.py)."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Request
from pydantic import BaseModel

router = APIRouter(tags=["downloading"])


class DownloadingFile(BaseModel):
    path: str
    size: int  # bytes there so far
    library_ids: list[str]  # every registered folder it lies in
    folder: str  # the folder it was seen in, as shown
    watched: bool  # false: nobody takes it in when it is whole, the folder has to be scanned again


@router.get("/downloading", response_model=list[DownloadingFile])
def downloading(request: Request):
    registry = request.app.state.registry
    libs = registry.list()
    out = []
    for lib_id, path, size in request.app.state.watcher.downloading():
        lib = registry.get(lib_id)
        if lib is not None:
            out.append(DownloadingFile(path=path, size=size, folder=lib.name, watched=lib.watched,
                                       library_ids=[x.id for x in libs if Path(path).is_relative_to(x.root)]))
    return sorted(out, key=lambda f: f.path.casefold())
