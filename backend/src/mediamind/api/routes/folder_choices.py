"""What is looked for in the folders inside a folder, and which are watched (core/ignored_folders.py)."""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from mediamind.core import folder_choices, ignored_folders
from mediamind.core.jobs import FolderBusy, Job

logger = logging.getLogger(__name__)

router = APIRouter(tags=["folder-choices"])


class SubfolderOut(BaseModel):
    path: str  # relative to the folder asked about, forward slashes
    name: str
    ignored: bool
    duplicates_only: bool  # nobody looks for faces there
    watched: bool  # false: the watch on the folder asked about leaves it out
    files: int | None  # how many of its files MediaMind knows; None: never scanned
    person: str | None  # whose own folder it is


class FolderChoicesOut(BaseModel):
    path: str
    name: str
    library_id: str | None
    watched: bool
    watched_for_faces: bool  # false while watched: new files are only checked for copies
    ignored_by: str | None  # the ignored folder this one is, or lies in
    duplicates_only_by: str | None  # the same for a folder kept for duplicates only
    folders: list[SubfolderOut]


class FolderChoicesIn(BaseModel):
    """What to change; folders named nowhere stay as they are. "" is the folder itself."""
    path: str
    ignore: list[str] = []
    duplicates_only: list[str] = []
    restore: list[str] = []  # faces and duplicates again
    unwatch: list[str] = []
    watch: list[str] = []


class FolderChoicesResult(BaseModel):
    removed: int  # files that left the index
    returned: int  # files known again; a scan of the folder brings their faces back
    ignored: int = 0  # folders now ignored
    restored: int = 0  # folders where more is looked for than before: they want a scan, known files or not
    duplicates_only: int = 0  # folders now kept for duplicates only
    faces_removed: int = 0  # files whose faces left the index while the file stayed
    waiting: bool = False  # saved, and counting; the records follow when the work running there is done


@router.get("/folder-choices", response_model=FolderChoicesOut)
def get_choices(path: str, request: Request):
    try:
        return ignored_folders.listing(request.app.state.registry, path)
    except NotADirectoryError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.put("/folder-choices", response_model=FolderChoicesResult)
def change_choices(body: FolderChoicesIn, request: Request):
    state = request.app.state
    registry = state.registry
    try:
        root = ignored_folders.place_of(registry, body.path)
        ignore, duplicates_only, restore, unwatch, watch = (
            ignored_folders.folders_in(root, rels)
            for rels in (body.ignore, body.duplicates_only, body.restore, body.unwatch, body.watch))
    except NotADirectoryError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))

    changed = [lib.id for lib in {lib.id: lib for f in (*ignore, *duplicates_only, *restore)
                                  for lib in ignored_folders.holding(registry, f)}.values()]
    # A scan keeps what it found until its end and would save it over the choice, and a move writes
    # where files lie: the records wait for them, the choice does not.
    waiting = False
    try:
        for library_id in changed:
            state.job_manager.wait_until_free(library_id, timeout=3.0)
    except FolderBusy:
        waiting = True

    folder_choices.change(watch=watch)
    if unwatch:
        ignored_folders.unwatch(registry, unwatch)
    back = [f for f in duplicates_only if folder_choices.ignored_at(f)]  # known again, not yet checked for copies
    if waiting:
        ignored_folders.choose_now(registry, ignore=ignore, duplicates_only=duplicates_only, restore=restore)
        settle(state)
        logger.info("folder choices: saved while a job works there; the records follow when it is done")
        return FolderChoicesResult(removed=0, returned=0, ignored=len(ignore), restored=len(restore) + len(back),
                                   duplicates_only=len(duplicates_only), waiting=True)
    returned = ignored_folders.restore(registry, restore) if restore else 0
    faces_removed = 0
    if duplicates_only:
        known, faces_removed = ignored_folders.duplicates_only(registry, duplicates_only)
        returned += known
    removed = ignored_folders.ignore(registry, ignore) if ignore else 0
    logger.info("folder choices: %d ignored, %d for duplicates only, %d back in full, %d no longer watched, %d watched",
                len(ignore), len(duplicates_only), len(restore), len(unwatch), len(watch))
    for library_id in changed:
        state.example_refresher.mark(library_id)
    if changed:
        state.copies_recheck.ask(changed)
    if restore or back or watch:
        state.watcher.look_again()
    return FolderChoicesResult(removed=removed, returned=returned, ignored=len(ignore), restored=len(restore) + len(back),
                               duplicates_only=len(duplicates_only), faces_removed=faces_removed)


def settle(state) -> Job | None:
    """Queue what choices saved during other work still have to do in the indexes; None when there
    is nothing. Asked for at start too: MediaMind may have been closed before its turn came."""
    registry = state.registry
    folders = ignored_folders.pending()
    if not folders:
        return None
    touched = list({lib.id: lib for f in folders for lib in ignored_folders.holding(registry, f)})

    def runner(ctx) -> dict:
        done = ignored_folders.settle(registry)
        for library_id in touched:
            state.example_refresher.mark(library_id)
        state.watcher.look_again()
        return done

    return state.job_manager.start("", "folder-choices", runner, folder=folders[0], takes=touched)
