"""Library management routes: register, list, unregister folders."""

from __future__ import annotations

import logging
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from mediamind.core import folder_choices, folder_role

logger = logging.getLogger(__name__)

router = APIRouter(tags=["libraries"])


class LibraryIn(BaseModel):
    path: str


class LibraryOut(BaseModel):
    id: str
    path: str
    name: str
    watched: bool = False
    watch_faces: bool = False
    role: str | None = None  # "inbox" | "people" | None (core/folder_role.py)


class FolderRef(BaseModel):
    id: str
    path: str
    name: str


class WatchStatusOut(BaseModel):
    """Whether new files in a folder are checked as they arrive (docs/WATCHDOG_PLAN.md D1)."""
    path: str
    library_id: str | None
    watched: bool  # this folder itself is marked
    covered_by: FolderRef | None  # a watched folder above it already covers it
    watched_inside: list[FolderRef]  # watched folders inside it
    faces: bool = False  # arrivals get faces found, not only the copy check (its own, or covered_by's)
    role: str | None = None  # "inbox" (a source) | "people" (a destination) | None: not said
    ignored_by: str | None = None  # the ignored folder it is, or lies in (core/folder_choices.py)
    duplicates_only_by: str | None = None  # the same for a folder kept for duplicates only


class WatchIn(BaseModel):
    path: str
    watched: bool
    faces: bool | None = None  # None: as it was; turning watching on for a source or destination: on
    # "inbox": a source, where new pictures arrive to be sorted out; "people": a destination, where
    # people's pictures are kept. Saved as the folder's role. None: the role stays as it was.
    role: str | None = None


@router.get("/libraries", response_model=list[LibraryOut])
def list_libraries(request: Request):
    return [LibraryOut(**lib.__dict__) for lib in request.app.state.registry.list()]


@router.post("/libraries", response_model=LibraryOut, status_code=201)
def add_library(body: LibraryIn, request: Request):
    # Timed so a slow registration (the s88 "scan does nothing" 100s hang) is
    # attributable from the log: if this elapsed is small the stall is client-side,
    # if large the backend registry.add is the culprit. See BLOCK5_UX_CORRECTION_PLAN Phase D.
    started = time.monotonic()
    try:
        lib = request.app.state.registry.add(Path(body.path))
    except NotADirectoryError as e:
        raise HTTPException(status_code=400, detail=f"Not a folder: {e}")
    finally:
        elapsed = time.monotonic() - started
        if elapsed > 2.0:
            logger.warning("POST /v1/libraries took %.1fs for %s", elapsed, body.path)
    return LibraryOut(**lib.__dict__)


def _ref(lib) -> FolderRef:
    return FolderRef(id=lib.id, path=lib.path, name=lib.name)


def _watch_status(registry, path: Path) -> WatchStatusOut:
    lib = registry.find(path)
    above = registry.watched_above(path)
    watched = bool(lib and lib.watched)
    return WatchStatusOut(
        path=str(path),
        library_id=lib.id if lib else None,
        watched=watched,
        covered_by=_ref(above) if above else None,
        watched_inside=[_ref(x) for x in registry.watched_below(path)],
        faces=registry.faces_watched(path),
        role=lib.role if lib else None,
        ignored_by=folder_choices.ignored_at(path),
        duplicates_only_by=folder_choices.duplicates_only_at(path),
    )


@router.get("/libraries/watch", response_model=WatchStatusOut)
def watch_status(request: Request, path: str | None = None, library_id: str | None = None):
    """By folder path (the folder view) or by library id (a scan that just finished)."""
    registry = request.app.state.registry
    if library_id is not None:
        lib = registry.get(library_id)
        if lib is None:
            raise HTTPException(status_code=404, detail="Unknown library")
        return _watch_status(registry, lib.root)
    if not path:
        raise HTTPException(status_code=422, detail="path or library_id is required")
    return _watch_status(registry, Path(path))


@router.put("/libraries/watch", response_model=WatchStatusOut)
def set_watch(body: WatchIn, request: Request):
    """Turn watching on (registering the folder if it never was) or off. Off only unmarks the
    folder; it stays registered with everything it knows."""
    if body.role is not None and body.role not in folder_role.ROLES:
        raise HTTPException(status_code=422, detail="role is inbox, people or null")
    registry = request.app.state.registry
    lib = registry.find(Path(body.path))
    if body.watched:
        if folder := folder_choices.ignored_at(lib.root if lib else body.path):
            raise HTTPException(status_code=409, detail=f"{Path(folder).name} is ignored. Stop ignoring it first.")
        folder_choices.change(watch=[lib.root if lib else body.path])
    if lib is None and body.watched:
        try:
            lib = registry.add(Path(body.path))
        except NotADirectoryError as e:
            raise HTTPException(status_code=400, detail=f"Not a folder: {e}")
    if lib is not None:
        had_faces = lib.watched and lib.watch_faces
        if body.role is not None and body.role != lib.role:
            lib = registry.set_role(lib.id, body.role)
            logger.info("folder role: %s is now %s (chosen when watching)", lib.name, body.role)
        faces = body.faces
        if faces is None and body.watched and (body.role is not None or not lib.watched) and lib.role in folder_role.ROLES:
            # A source is watched to sort what arrives; a destination to check what lands in
            # people's folders. Both need faces, not only the copy check (D15, extended in s165).
            faces = True
        registry.set_watched(lib.id, body.watched, faces)
        if had_faces and not (lib.watched and lib.watch_faces):  # faces off, or no longer watched
            _forget_unknown_faces(lib.id)
        logger.info("watch %s (faces %s): %s", "on" if body.watched else "off",
                    "on" if lib.watch_faces else "off", lib.path)
    return _watch_status(registry, lib.root if lib else Path(body.path))


def _forget_unknown_faces(library_id: str) -> None:
    """Faces stop being looked for here: its strangers leave the "Who is this?" groups."""
    from mediamind.core import unknown_faces
    from mediamind.store import global_people as gp_store

    gp = gp_store.open_global_db()
    try:
        unknown_faces.forget_library(gp, library_id)
    finally:
        gp.close()


@router.delete("/libraries/{library_id}", status_code=204)
def remove_library(library_id: str, request: Request):
    # Unregisters the folder from MediaMind only — never deletes user files.
    if not request.app.state.registry.remove(library_id):
        raise HTTPException(status_code=404, detail="Unknown library")
