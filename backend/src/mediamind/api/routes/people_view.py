"""People view: cross-library overview (Faces + Folders modes), pins and
user-made collections. See docs/PEOPLE_VIEW_V2_DESIGN.md. Every write here
changes only `people_layout.json` in app data — never a file on disk."""

from __future__ import annotations

import itertools
import json
import sqlite3
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response

from mediamind.api.models import (
    PeopleCollectionNameIn,
    PeopleCollectionOut,
    PeopleDuplicateOut,
    PeopleEntryOut,
    PeopleKeysIn,
    PeopleMergeIn,
    PeopleNamesIn,
    PeopleMemberOut,
    PeopleNodeOut,
    PeopleOverviewOut,
    PeoplePinIn,
    PeoplePinOut,
)
from mediamind.core import same_person
from mediamind.core.jobs import FolderBusy
from mediamind.core.faces.teach import name_key
from mediamind.core.global_people import open_library_db, resolve_link_suggestion
from mediamind.core.kept_answers import KEPT_HEADER
from mediamind.core.people_overview import Entry, Node, load_entries, load_overview
from mediamind.store import global_people as gp_store
from mediamind.store import unified_overview
from mediamind.store.db import LibraryOffline, reads_unified
from mediamind.api.routes.persons import render_face_thumb
from mediamind.store.persons import get_face, latest_faces_scan, merge_persons
from mediamind.store.people_layout import PeopleLayoutStore

router = APIRouter(tags=["people-view"], prefix="/people-view")


def people_layout(state) -> PeopleLayoutStore:
    store = getattr(state, "people_layout", None)
    if store is None:
        store = state.people_layout = PeopleLayoutStore()
    return store


def _layout(request: Request) -> PeopleLayoutStore:
    return people_layout(request.app.state)


def _entry_out(e: Entry) -> PeopleEntryOut:
    return PeopleEntryOut(
        id=e.id,
        name=e.name,
        auto_label=e.auto_label,
        face_count=e.face_count,
        media_count=e.media_count,
        members=[PeopleMemberOut(**vars(m)) for m in e.members],
        keys=e.keys,
        folder_path=e.folder_path,
        pinned=e.pinned,
        collection_id=e.collection_id,
        duplicates=[PeopleDuplicateOut(entry_id=i, similarity=s) for i, s in e.duplicates],
    )


def _node_out(n: Node) -> PeopleNodeOut:
    return PeopleNodeOut(
        kind=n.kind,  # type: ignore[arg-type]
        id=n.id,
        path=n.path,
        name=n.name,
        person_ids=n.person_ids,
        subgroups=[_node_out(g) for g in n.subgroups],
        total_persons=n.total_persons,
        pinned=n.pinned,
    )


def _walk(nodes: list[Node]):
    for n in nodes:
        yield n
        yield from _walk(n.subgroups)


def _resolve_pins(pin_keys: list[str], entries: list[Entry], forest: list[Node]) -> list[PeoplePinOut]:
    entry_of_key = {k: e for e in entries for k in e.keys}
    folder_nodes = {n.path: n for n in _walk(forest) if n.kind == "group"}
    coll_nodes = {n.id: n for n in _walk(forest) if n.kind == "collection"}
    out: list[PeoplePinOut] = []
    seen: set[str] = set()
    for key in pin_keys:
        if key.startswith("p:"):
            e = entry_of_key.get(key)
            if e is not None:
                if e.id in seen:
                    continue  # several keys of one identity pin it once
                seen.add(e.id)
            out.append(
                PeoplePinOut(
                    key=key,
                    kind="person",
                    ref_id=e.id if e else None,
                    label=(e.name or e.auto_label) if e else None,
                    available=e is not None,
                )
            )
        elif key.startswith("f:"):
            n = folder_nodes.get(key[2:])
            out.append(
                PeoplePinOut(
                    key=key,
                    kind="folder",
                    ref_id=n.id if n else None,
                    label=n.name if n else key[2:].replace("\\", "/").rsplit("/", 1)[-1],
                    available=n is not None,
                )
            )
        elif key.startswith("c:"):
            n = coll_nodes.get(key[2:])
            out.append(
                PeoplePinOut(
                    key=key,
                    kind="collection",
                    ref_id=n.id if n else None,
                    label=n.name if n else None,
                    available=n is not None,
                )
            )
    return out


@router.get("/overview", response_model=PeopleOverviewOut)
def overview(request: Request, kept: bool = False):
    """Everyone, their folder groups, collections, pins and hidden people. On the one index this is
    the People page's snapshot (core/people_hub.py): made once, then the same bytes until something
    changes, each entry with its file counts and tags. With `kept` the answer never waits: it may be
    from before the last change (right after a start, the last run's), and is then marked with
    KEPT_HEADER so that the page asks again."""
    from mediamind.core import people_hub

    if kept and not people_hub.ready() and reads_unified() and (body := people_hub.last_run()) is not None:
        people_hub.warm(request.app.state.registry, _layout(request))
        return Response(body, media_type="application/json", headers={KEPT_HEADER: "1"})
    try:
        snap = people_hub.snapshot(request.app.state.registry, _layout(request), kept)
    except people_hub.NotOneIndex:
        entries, forest, collections, pin_keys, hidden = load_overview(request.app.state.registry, _layout(request))
        return _overview_out(entries, forest, collections, pin_keys, hidden)
    if snap.overview_json is None:
        people = snap.people
        entries = [p.entry for p in people.values()]
        out = _overview_out(entries, snap.forest, snap.collections, snap.pins, snap.hidden)
        for e in out.entries:
            p = people[e.id]
            e.files, e.home_files = len(p.all_files), len(p.home_files)
            e.elsewhere_files, e.home = len(p.seen - p.home_files), p.home
            e.tags, e.folder_tags = list(p.tags), list(p.folder_tags)
            e.ref, e.last = p.ref, round(p.last)
            e.again = p.again
            e.faces = [f"{library_id}/{face_id}" for library_id, face_id in p.faces]
        out.families = people_hub.families(snap)
        _count_files(out.tree, snap.tree)
        snap.overview_json = out.model_dump_json().encode()
        people_hub.keep_for_next_start(snap.overview_json)
    old = kept and not people_hub.is_current(snap)
    return Response(snap.overview_json, media_type="application/json", headers={KEPT_HEADER: "1"} if old else None)


def _count_files(nodes: list[PeopleNodeOut], tree) -> None:
    """Each folder card says how many files sit at or below it: O(1) per card,
    the totals were summed once when the snapshot was built."""
    for n in nodes:
        if n.kind == "group":
            key = tree.locate(n.path)
            n.files = tree.dirs[key].total if key is not None else None
        _count_files(n.subgroups, tree)


def _overview_out(entries, forest, collections, pin_keys, hidden) -> PeopleOverviewOut:
    return PeopleOverviewOut(
        entries=[_entry_out(e) for e in entries],
        tree=[_node_out(n) for n in forest],
        collections=[PeopleCollectionOut(**c) for c in collections],
        pins=_resolve_pins(pin_keys, entries, forest),
        hidden=[_entry_out(e) for e in hidden],
    )


@router.post("/pins")
def pin(body: PeoplePinIn, request: Request):
    _layout(request).pin(body.key)
    return {"ok": True}


@router.post("/unpin")
def unpin(body: PeopleKeysIn, request: Request):
    _layout(request).unpin(body.keys)
    return {"ok": True}


@router.put("/pins/order")
def reorder_pins(body: PeopleKeysIn, request: Request):
    _layout(request).reorder_pins(body.keys)
    return {"ok": True}


@router.post("/collections", response_model=PeopleCollectionOut)
def create_collection(body: PeopleCollectionNameIn, request: Request):
    if not body.name.strip():
        raise HTTPException(status_code=422, detail="A collection needs a name")
    return PeopleCollectionOut(**_layout(request).create_collection(body.name))


@router.patch("/collections/{collection_id}")
def rename_collection(collection_id: str, body: PeopleCollectionNameIn, request: Request):
    if not body.name.strip():
        raise HTTPException(status_code=422, detail="A collection needs a name")
    if not _layout(request).rename_collection(collection_id, body.name):
        raise HTTPException(status_code=404, detail="Unknown collection")
    return {"ok": True}


@router.delete("/collections/{collection_id}")
def delete_collection(collection_id: str, request: Request):
    if not _layout(request).delete_collection(collection_id):
        raise HTTPException(status_code=404, detail="Unknown collection")
    return {"ok": True}


@router.post("/collections/{collection_id}/members")
def add_collection_members(collection_id: str, body: PeopleKeysIn, request: Request):
    """Drag-drop target: moves (never copies) these people/folders into the
    collection, out of any other."""
    if not _layout(request).add_members(collection_id, body.keys):
        raise HTTPException(status_code=404, detail="Unknown collection")
    return {"ok": True}


@router.post("/collections/remove-members")
def remove_collection_members(body: PeopleKeysIn, request: Request):
    """Returns these people/folders to their automatic place."""
    _layout(request).remove_members(body.keys)
    return {"ok": True}


@router.post("/hide")
def hide(body: PeopleKeysIn, request: Request):
    """"Remove this person": ignored in the People view from now on, including
    after rescans (keyed by person id). Nothing on disk or in scan data changes."""
    _layout(request).hide(body.keys)
    return {"ok": True}


@router.post("/unhide")
def unhide(body: PeopleKeysIn, request: Request):
    _layout(request).unhide(body.keys)
    return {"ok": True}


def _two_names(body: PeopleNamesIn) -> tuple[str, str]:
    a, b = name_key(body.keep), name_key(body.drop)
    if not a or not b or a == b:
        raise HTTPException(status_code=422, detail="Two different names are needed")
    return a, b


@router.post("/same-person")
def merge_same_person(body: PeopleNamesIn, request: Request):
    """The user said two names are one person: everything under `drop` moves to `keep`."""
    _two_names(body)
    scan = next((j for j in request.app.state.job_manager.active_jobs() if j.type == "faces" and j.state == "running"), None)
    if scan is not None:  # it would save the old name over this: the app asks again until it is done
        raise FolderBusy(scan)
    try:
        same_person.merge_names(request.app.state.registry, body.keep, body.drop)
    except (LibraryOffline, OSError) as exc:
        raise HTTPException(status_code=409, detail="A folder of these two can't be reached. Connect it first.") from exc
    return {"ok": True}


@router.post("/not-same-person")
def keep_apart(body: PeopleNamesIn, request: Request):
    _layout(request).keep_apart(*_two_names(body))
    return {"ok": True}


def _parse_person_key(key: str) -> tuple[str, int]:
    _, library_id, person_id = key.split(":", 2)
    return library_id, int(person_id)


@router.post("/merge")
def merge(body: PeopleMergeIn, request: Request):
    """Merge one identity into another. Members in the same library are merged
    outright (faces move, centroid recomputed); a member from a library the
    target has no person in is linked into the target's global identity."""
    registry = request.app.state.registry
    try:
        sources = [_parse_person_key(k) for k in body.source_keys if k.startswith("p:")]
        targets = [_parse_person_key(k) for k in body.target_keys if k.startswith("p:")]
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Malformed person key") from exc
    if not sources or not targets or set(sources) & set(targets):
        raise HTTPException(status_code=422, detail="Nothing to merge")

    target_in_lib = {lib_id: pid for lib_id, pid in targets}
    for lib_id, pid in sources:
        if lib_id not in target_in_lib:
            continue
        lib = registry.get(lib_id)
        if lib is None:
            raise HTTPException(status_code=404, detail="Unknown library")
        conn = open_library_db(lib)
        try:
            if not merge_persons(conn, pid, target_in_lib[lib_id]):
                raise HTTPException(status_code=422, detail="Cannot merge these two people")
        finally:
            conn.close()

    cross = [(lib_id, pid) for lib_id, pid in sources if lib_id not in target_in_lib]
    if cross:
        t_lib, t_pid = targets[0]
        gp_conn = gp_store.open_global_db()
        try:
            if gp_store.global_for_local(gp_conn, t_lib, t_pid) is None:
                entry = next((e for e in load_entries(registry)[0] if f"p:{t_lib}:{t_pid}" in e.keys), None)
                gid = gp_store.create_global_person(gp_conn, (entry.name if entry else None) or "Person")
                gp_store.link(gp_conn, gid, t_lib, t_pid, _provider_id(registry, t_lib))
            for lib_id, pid in cross:
                resolve_link_suggestion(gp_conn, t_lib, t_pid, lib_id, pid, _provider_id(registry, lib_id))
        finally:
            gp_conn.close()
    return {"ok": True}


def _provider_id(registry, library_id: str) -> str:
    lib = registry.get(library_id)
    if lib is None:
        raise HTTPException(status_code=404, detail="Unknown library")
    conn = open_library_db(lib)
    try:
        scan = latest_faces_scan(conn)
        if scan is None:
            raise HTTPException(status_code=422, detail="Library has no face scan")
        return json.loads(scan["params"] or "{}").get("provider_id", "")
    finally:
        conn.close()


_THUMB_FACES_TRIED = 8
_THUMB_TIME_BUDGET_S = 25.0  # a hung video decode must not stall a card forever
_VERIFY_BATCH_BUDGET_S = 40.0


def _person_faces(lib, person_id: int):
    """(person name, the person's largest faces) in one library."""
    conn = open_library_db(lib)
    try:
        row = conn.execute("SELECT name FROM persons WHERE id = ?", (person_id,)).fetchone()
        face_ids = [
            r["id"]
            for r in conn.execute(
                "SELECT id FROM faces WHERE person_id = ? "
                "ORDER BY (bbox_x2 - bbox_x1) * (bbox_y2 - bbox_y1) DESC LIMIT ?",
                (person_id, _THUMB_FACES_TRIED),
            ).fetchall()
        ]
        return (row["name"] if row else None), [i for i in (get_face(conn, fid) for fid in face_ids) if i is not None]
    finally:
        conn.close()


def _same_person_elsewhere(registry, library_id: str, person_id: int, name: str | None) -> list[tuple[str, int]]:
    """The same person in other folders: linked to the same global person, or carrying the
    same name. A person is one set across every folder, so their face can come from any."""
    found: list[tuple[str, int]] = []
    gp = gp_store.open_global_db()
    try:
        gid = gp_store.global_for_local(gp, library_id, person_id)
        if gid is not None:
            found = [(l.library_id, l.local_person_id) for l in gp_store.links_for_global(gp, gid)
                     if l.library_id != library_id]
    finally:
        gp.close()
    if name:
        key = name_key(name)
        one_index = reads_unified()
        if one_index:
            registered = {lib.id for lib in registry.list()}
            found += [(lib_id, pid) for lib_id, pid in unified_overview.persons_by_folder(key, name_key)
                      if lib_id != library_id and lib_id in registered]
        for lib in [] if one_index else registry.list():
            if lib.id == library_id:
                continue
            try:
                conn = open_library_db(lib)
                try:
                    found += [(lib.id, r["id"]) for r in conn.execute("SELECT id, name FROM persons WHERE name IS NOT NULL")
                              if name_key(r["name"]) == key]
                finally:
                    conn.close()
            except (LibraryOffline, OSError, sqlite3.Error):
                continue  # folder offline or not indexed yet
    return list(dict.fromkeys(found))


def _probe_person(request: Request, library_id: str, person_id: int, size: int, deadline: float | None = None):
    """Try a person's largest faces, in turn, until one can be cropped; when this folder has
    none, the same person's faces in other folders.
    Returns ("ok", response), ("unusable", None) or ("unknown", None).

    "unusable": the person has no faces anywhere and no name, or every local face's file is
    present but cannot be decoded — not a person, a recognition mistake; it is recorded so it
    leaves the People view for good. "unknown": missing files or a slow decode are not evidence
    (drive unplugged, file moved), so nothing is recorded."""
    registry = request.app.state.registry
    lib = registry.get(library_id)
    if lib is None:
        return "unknown", None
    name, infos = _person_faces(lib, person_id)

    def elsewhere():
        for other_id, other_pid in _same_person_elsewhere(registry, library_id, person_id, name):
            other = registry.get(other_id)
            if other is None:
                continue
            try:
                yield other_id, Path(other.path), _person_faces(other, other_pid)[1]
            except (LibraryOffline, OSError, sqlite3.Error):
                continue

    started = time.monotonic()
    inconclusive = False
    local_done = False
    # Other folders are only opened once this folder's faces are all used up (none, or their
    # files moved/unplugged): a person is one set, so any folder's face will do.
    for source_id, root, faces in itertools.chain([(library_id, Path(lib.path), infos)], elsewhere()):
        for info in faces:
            if time.monotonic() - started > _THUMB_TIME_BUDGET_S or (deadline is not None and time.monotonic() > deadline):
                return "unknown", None
            status, response = render_face_thumb(source_id, root, info, size)
            if response is not None:
                return "ok", response
            if status == "missing" and not local_done:
                inconclusive = True
        local_done = True
    if inconclusive or (not infos and name):
        return "unknown", None

    _layout(request).mark_unusable(f"p:{library_id}:{person_id}")
    # A thumbnail is a read, so nothing else drops the People page's snapshot: without this the
    # person stays on the page until a background rebuild lands.
    from mediamind.core import people_hub

    people_hub.forget()
    return "unusable", None


@router.get("/persons/{library_id}/{person_id}/thumbnail")
def person_thumbnail(
    library_id: str,
    person_id: int,
    request: Request,
    size: int = Query(default=160, ge=48, le=512),
):
    """The face to show on a person's card: the largest face that can be cropped.
    A face that cannot be decoded is skipped for the next, within this one request.
    410 means the engine found this is not a person (see `_probe_person`); 404 means
    no face is available right now."""
    if request.app.state.registry.get(library_id) is None:
        raise HTTPException(status_code=404, detail="Unknown library")
    status, response = _probe_person(request, library_id, person_id, size)
    if response is not None:
        return response
    if status == "unusable":
        raise HTTPException(status_code=410, detail="Not a usable person")
    raise HTTPException(status_code=404, detail="No face is available right now")


@router.post("/verify")
def verify(body: PeopleKeysIn, request: Request):
    """Background sweep, in small batches from the People page: run the card
    thumbnail check for these persons now (which also warms the thumbnail cache)
    and report the ones found not to be people. Persons not reached inside the batch
    time budget are simply left for the next sweep."""
    deadline = time.monotonic() + _VERIFY_BATCH_BUDGET_S
    unusable: list[str] = []
    for key in body.keys:
        if time.monotonic() > deadline:
            break
        try:
            _, library_id, person_id = key.split(":", 2)
            status, _ = _probe_person(request, library_id, int(person_id), 160, deadline)
        except (ValueError, OSError):
            continue
        if status == "unusable":
            unusable.append(key)
    return {"unusable": unusable}
