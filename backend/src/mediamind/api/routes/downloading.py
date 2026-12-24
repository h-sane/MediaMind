"""GET /v1/downloading: files another program is still writing, in watched and scanned folders.
Nothing reads them until they are whole (core/downloading.py)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel

from mediamind.core.copies import Roots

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
    libs = {lib.id: lib for lib in registry.list()}
    ids: dict[str, list[str]] = {}
    for lib in libs.values():
        ids.setdefault(lib.path, []).append(lib.id)
    roots = Roots(ids)  # asked every few seconds: no path objects for each file and folder
    out = []
    for lib_id, path, size in request.app.state.watcher.downloading():
        lib = libs.get(lib_id)
        if lib is not None:
            out.append(DownloadingFile(path=path, size=size, folder=lib.name, watched=lib.watched,
                                       library_ids=[i for r in roots.above(path) for i in ids[r]] or [lib_id]))
    return sorted(out, key=lambda f: f.path.casefold())
