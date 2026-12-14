"""Person management routes: list, rename, merge, media, face thumbnail."""

from __future__ import annotations

import hashlib
import io
import json
import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse

from mediamind.api.models import (
    FaceReassignIn,
    MergeSuggestionDismissIn,
    MergeSuggestionOut,
    PersonMediaItemOut,
    PersonMergeIn,
    FolderPeopleTreeOut,
    GroupOut,
    PeopleTreeOut,
    PersonOut,
    PersonPrimaryFolderIn,
    PersonRenameIn,
    PersonsOut,
    RecurringUnnamedOut,
)
from mediamind.config import face_thumb_cache_dir
from mediamind.core.faces import corrections
from mediamind.core.faces.engine import load_frame
from mediamind.core.libraries import LibraryRegistry
from mediamind.core.organize_plan import safe_dest_folder_rel
from mediamind.store.bindings import placement_confirmed_pending_ids
from mediamind.store import unified_overview
from mediamind.store.db import open_library_db, reads_unified
from mediamind.store.people_tree import GroupNode, build_people_tree
from mediamind.store.persons import (
    dismiss_merge_suggestion,
    get_face,
    RECURRENCE_FLOOR,
    PersonSummary,
    list_person_summaries,
    list_recurring_unnamed,
    merge_persons,
    merge_suggestions,
    person_media,
    person_placement_media,
    rename_person,
    set_primary_folder,
    latest_faces_scan,
)
from mediamind.store.pending_repeats import open_folded
from mediamind.store.rejected_faces import reject_face
from mediamind.store.unprocessed import manual_tagged_paths

logger = logging.getLogger(__name__)
router = APIRouter(tags=["persons"])


def _registry(request: Request) -> LibraryRegistry:
    return request.app.state.registry


def _get_library_and_root(request: Request, library_id: str) -> tuple:
    lib = _registry(request).get(library_id)
    if lib is None:
        raise HTTPException(status_code=404, detail="Unknown library")
    return lib, Path(lib.path)


def _open_library_db(library_root: Path):
    return open_library_db(library_root)


@router.get("/libraries/{library_id}/persons", response_model=PersonsOut)
def list_persons(library_id: str, request: Request):
    _, library_root = _get_library_and_root(request, library_id)
    conn = _open_library_db(library_root)
    try:
        scan = latest_faces_scan(conn)
        if scan is None:
            raise HTTPException(
                status_code=404,
                detail="No face scan found — run a scan first",
            )

        params = json.loads(scan["params"] or "{}")
        summary = json.loads(scan["summary"] or "{}")
        provider_id: str = params.get("provider_id", "")

        summaries = list_person_summaries(conn, provider_id)
        persons = [
            PersonOut(
                id=s.id,
                auto_label=s.auto_label,
                name=s.name,
                face_count=s.face_count,
                media_count=s.media_count,
                sample_face_ids=s.sample_face_ids,
                primary_folder_path=s.primary_folder_path,
            )
            for s in summaries
        ]

        unassigned = conn.execute(
            "SELECT COUNT(*) FROM faces WHERE person_id IS NULL AND provider_id = ?",
            (provider_id,),
        ).fetchone()[0]

        # The questions review actually asks (answered, repeated and waiting ones excluded).
        suppressed = placement_confirmed_pending_ids(conn)
        pending_count = sum(1 for i in open_folded(conn) if i not in suppressed)

        multi_person_count = conn.execute(
            """
            SELECT COUNT(*) FROM (
                SELECT file_id FROM faces
                WHERE provider_id = ? AND person_id IS NOT NULL
                GROUP BY file_id
                HAVING COUNT(DISTINCT person_id) >= 2
            )
            """,
            (provider_id,),
        ).fetchone()[0]

    finally:
        conn.close()

    return PersonsOut(
        scan_id=scan["id"],
        scanned_at=scan["finished_at"],
        provider_id=provider_id,
        persons=persons,
        unassigned_faces=unassigned,
        no_face_files=summary.get("no_face_files", 0),
        unreadable_files=summary.get("unreadable_files", 0),
        pending_count=pending_count,
        multi_person_count=multi_person_count,
    )


def _group_to_out(node: GroupNode) -> GroupOut:
    return GroupOut(
        path=node.path,
        name=node.name,
        subgroups=[_group_to_out(g) for g in node.subgroups],
        persons=[
            PersonOut(
                id=p.id,
                auto_label=p.auto_label,
                name=p.name,
                face_count=p.face_count,
                media_count=p.media_count,
                sample_face_ids=p.sample_face_ids,
                primary_folder_path=p.primary_folder_path,
            )
            for p in node.persons
        ],
        total_persons=node.total_persons,
    )


@router.get("/libraries/{library_id}/people-tree", response_model=PeopleTreeOut)
def people_tree(library_id: str, request: Request):
    """Person-centric People-tab projection (ADR-0007/0008): the nested Group
    tree with named Persons homed under the folder containing their Primary
    Location. Media is reached by drilling to a Person (person-media endpoint) —
    Groups never hold files directly."""
    _, library_root = _get_library_and_root(request, library_id)
    conn = _open_library_db(library_root)
    try:
        scan = latest_faces_scan(conn)
        if scan is None:
            raise HTTPException(
                status_code=404, detail="No face scan found — run a scan first"
            )
        params = json.loads(scan["params"] or "{}")
        provider_id: str = params.get("provider_id", "")
        root = build_people_tree(list_person_summaries(conn, provider_id))
    finally:
        conn.close()
    return PeopleTreeOut(
        scan_id=scan["id"],
        scanned_at=scan["finished_at"],
        root=_group_to_out(root),
    )


@router.get("/people-trees", response_model=list[FolderPeopleTreeOut])
def people_trees(request: Request):
    """Every folder's people tree in one request, for the People sidebar, which asked each folder
    in turn. With the one index the folders' people come from one pass (`folder_people`); with the
    folder indexes each is read as `people_tree` reads it. Folders with no face scan are left out."""
    libraries = request.app.state.registry.list()
    out: list[FolderPeopleTreeOut] = []
    if reads_unified():
        scans = unified_overview.latest_face_scans(libraries)
        people = unified_overview.folder_people(libraries)
        for lib in libraries:
            if lib.id not in scans or lib.id not in people:
                continue
            summaries = [PersonSummary(
                id=p["id"], auto_label=p["auto_label"], name=p["name"], face_count=p["faces"],
                media_count=p["media"], sample_face_ids=p["samples"], primary_folder_path=p["primary_folder_path"])
                for p in people[lib.id][1]]
            scan_id, finished_at = scans[lib.id]
            out.append(FolderPeopleTreeOut(library_id=lib.id, scan_id=scan_id, scanned_at=finished_at,
                                           root=_group_to_out(build_people_tree(summaries))))
        return out
    for lib in libraries:
        try:
            tree = people_tree(lib.id, request)
        except HTTPException:  # no face scan yet
            continue
        except Exception:  # offline or unreadable: the sidebar keeps the other folders
            logger.info("people tree of a folder left out: it cannot be read", exc_info=True)
            continue
        out.append(FolderPeopleTreeOut(library_id=lib.id, **tree.model_dump()))
    return out


@router.get(
    "/libraries/{library_id}/recurring-unnamed",
    response_model=RecurringUnnamedOut,
)
def list_recurring_unnamed_endpoint(
    library_id: str,
    request: Request,
    min_appearances: int = Query(RECURRENCE_FLOOR, ge=1),
):
    """ADR-0001 recurring-unnamed-faces browse surface: unnamed clusters ranked
    by how many distinct media they appear in, above the Q13 recurrence floor.
    Pass `min_appearances=1` for the "show all" escape hatch."""
    _, library_root = _get_library_and_root(request, library_id)
    conn = _open_library_db(library_root)
    try:
        scan = latest_faces_scan(conn)
        if scan is None:
            raise HTTPException(
                status_code=404, detail="No face scan found — run a scan first"
            )
        params = json.loads(scan["params"] or "{}")
        provider_id: str = params.get("provider_id", "")
        summaries, total_unnamed = list_recurring_unnamed(
            conn, provider_id, min_appearances
        )
    finally:
        conn.close()

    return RecurringUnnamedOut(
        persons=[
            PersonOut(
                id=s.id,
                auto_label=s.auto_label,
                name=s.name,
                face_count=s.face_count,
                media_count=s.media_count,
                sample_face_ids=s.sample_face_ids,
                primary_folder_path=s.primary_folder_path,
            )
            for s in summaries
        ],
        min_appearances=min_appearances,
        total_unnamed=total_unnamed,
    )


@router.patch("/libraries/{library_id}/persons/{person_id}")
def rename_person_endpoint(
    library_id: str, person_id: int, body: PersonRenameIn, request: Request
):
    _, library_root = _get_library_and_root(request, library_id)
    conn = _open_library_db(library_root)
    try:
        ok = rename_person(conn, person_id, body.name)
    finally:
        conn.close()
    if not ok:
        raise HTTPException(status_code=404, detail="Unknown person")
    return {"ok": True}


@router.put("/libraries/{library_id}/persons/{person_id}/primary-folder")
def set_person_primary_folder_endpoint(
    library_id: str, person_id: int, body: PersonPrimaryFolderIn, request: Request
):
    """Set (or clear, with path=null) a person's primary folder — a
    library-relative destination organize/export can route this person's
    matched files into directly (see organize.py's `person_id` scoping).
    Validated server-side via `safe_dest_folder_rel` (rejects absolute paths,
    `..`, and library-root escapes) so a client can never smuggle in a path
    outside the library."""
    _, library_root = _get_library_and_root(request, library_id)
    path = body.path
    if path is not None:
        try:
            path = safe_dest_folder_rel(path, library_root)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    conn = _open_library_db(library_root)
    try:
        ok = set_primary_folder(conn, person_id, path)
    finally:
        conn.close()
    if not ok:
        raise HTTPException(status_code=404, detail="Unknown person")
    return {"ok": True, "primary_folder_path": path}


@router.post("/libraries/{library_id}/persons/merge")
def merge_persons_endpoint(
    library_id: str, body: PersonMergeIn, request: Request
):
    _, library_root = _get_library_and_root(request, library_id)
    conn = _open_library_db(library_root)
    try:
        ok = merge_persons(conn, body.source_id, body.target_id)
    finally:
        conn.close()
    if not ok:
        raise HTTPException(
            status_code=422,
            detail="Cannot merge: unknown persons, same person, or provider mismatch",
        )
    return {"ok": True}


@router.get(
    "/libraries/{library_id}/persons/merge-suggestions",
    response_model=list[MergeSuggestionOut],
)
def merge_suggestions_endpoint(library_id: str, request: Request):
    """Proactive "are these the same person?" pairs (Phase 5) — close centroids
    the split-biased clustering left as separate persons, ranked most-similar
    first, for one-click merge."""
    _, library_root = _get_library_and_root(request, library_id)
    conn = _open_library_db(library_root)
    try:
        scan = latest_faces_scan(conn)
        if scan is None:
            return []
        provider_id = json.loads(scan["params"] or "{}").get("provider_id", "")
        suggestions = merge_suggestions(conn, provider_id)
    finally:
        conn.close()
    return [
        MergeSuggestionOut(person_a=s.person_a, person_b=s.person_b, similarity=s.similarity)
        for s in suggestions
    ]


@router.post("/libraries/{library_id}/persons/merge-suggestions/dismiss")
def dismiss_merge_suggestion_endpoint(library_id: str, body: MergeSuggestionDismissIn, request: Request):
    """"Not the same person" — durably suppress this pair from future
    merge-suggestion results (survives reload and most rescans)."""
    _, library_root = _get_library_and_root(request, library_id)
    conn = _open_library_db(library_root)
    try:
        dismiss_merge_suggestion(conn, body.person_a_id, body.person_b_id)
    finally:
        conn.close()
    return {"ok": True}


@router.get(
    "/libraries/{library_id}/persons/{person_id}/media",
    response_model=list[PersonMediaItemOut],
)
def list_person_media(library_id: str, person_id: int, request: Request):
    _, library_root = _get_library_and_root(request, library_id)
    conn = _open_library_db(library_root)
    try:
        items = person_media(conn, person_id)
        placement = person_placement_media(conn, person_id)
        manual = manual_tagged_paths(conn, person_id)
    finally:
        conn.close()
    return [
        PersonMediaItemOut(
            file_id=fi.file_id,
            path=fi.path,
            abs_path=str(library_root / fi.path),
            kind=fi.kind,
            face_id=fi.id,
            bbox=fi.bbox,
        )
        for fi in items
    ] + [
        PersonMediaItemOut(
            file_id=pf.file_id,
            path=pf.path,
            abs_path=str(library_root / pf.path),
            kind=pf.kind,
            via_placement=True,
        )
        for pf in placement
    ] + [
        PersonMediaItemOut(
            file_id=file_id if file_id is not None else -1,
            path=path,
            abs_path=str(library_root / path),
            kind=kind,
            via_manual=True,
        )
        for path, kind, file_id in manual
    ]


@router.patch("/libraries/{library_id}/faces/{face_id}/person")
def reassign_face_endpoint(library_id: str, face_id: int, body: FaceReassignIn, request: Request):
    """Manually move a face to a different person from that person's own
    media view — for correcting a misclassification after the fact, not part
    of the pending-review queue (see `api/routes/pending.py` for that)."""
    _, library_root = _get_library_and_root(request, library_id)
    conn = _open_library_db(library_root)
    try:
        ok = get_face(conn, face_id) is not None
        if ok:
            corrections.name_faces(request.app.state.registry, library_id, conn, [face_id], person_id=body.person_id)
    finally:
        conn.close()
    if not ok:
        raise HTTPException(status_code=404, detail="Unknown face id")
    return {"ok": True}


@router.post("/libraries/{library_id}/faces/{face_id}/reject")
def reject_face_endpoint(library_id: str, face_id: int, request: Request):
    """Flag a specific detection as "not a face" (background/object false
    positive) — removes it, and the same face in the file's other frames,
    immediately and keeps them from resurfacing on future rescans of the same
    file. Returns every removed face id."""
    _, library_root = _get_library_and_root(request, library_id)
    conn = _open_library_db(library_root)
    try:
        result = reject_face(conn, face_id)
    finally:
        conn.close()
    if result is None:
        raise HTTPException(status_code=404, detail="Unknown face id")
    return {"ok": True, "face_ids": list(result.face_ids)}


_THUMB_CACHE_HEADERS = {"Cache-Control": "public, max-age=31536000, immutable"}


def _face_thumb_cache_key(path: str, frame_no: int, bbox: tuple[float, float, float, float], size: int) -> str:
    """Keyed by the face's actual crop inputs (file path, frame, bbox, size),
    not `faces.id` — a rescan deletes and reinserts `faces` rows, so the same
    id can be reused for an entirely different face after a rescan. Keying by
    id would risk serving a stale cached crop for the wrong face forever;
    keying by what actually determines the pixels means a same-face id churn
    across rescans still hits the same cache entry (a feature, not a bug)."""
    raw = f"{path}|{frame_no}|{bbox[0]:.2f},{bbox[1]:.2f},{bbox[2]:.2f},{bbox[3]:.2f}|{size}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


@router.get("/libraries/{library_id}/faces/{face_id}/thumbnail")
def face_thumbnail(
    library_id: str,
    face_id: int,
    request: Request,
    size: int = Query(default=192, ge=48, le=512),
):
    """Return a cropped JPEG thumbnail of a face, disk-cached in the app data
    dir (off-drive, per ADR-0004) so repeat requests (a People grid re-mounting,
    scrolling back up) skip the full frame decode (F14) AND keep rendering when
    the library's drive is unmounted — an on-drive cache used to vanish with the
    drive. The cache key is the library-relative path + frame + bbox + size, so
    it is computable and hits even while the original is offline.

    Keyed by faces.id for lookup — the endpoint cannot read arbitrary files;
    only faces from a scan are accessible (same rationale as duplicates
    thumbnail) — but the cache file itself is keyed by the crop's actual
    inputs, see `_face_thumb_cache_key`.
    """
    _, library_root = _get_library_and_root(request, library_id)
    conn = _open_library_db(library_root)
    try:
        info = get_face(conn, face_id)
    finally:
        conn.close()

    if info is None:
        raise HTTPException(status_code=404, detail="Unknown face id")

    status, response = render_face_thumb(library_id, library_root, info, size)
    if response is None:
        if status == "missing":
            raise HTTPException(status_code=404, detail="The file is missing or its drive is out of reach")
        detail = "Thumbnail error: empty crop" if status == "crop_failed" else "Could not decode frame for thumbnail"
        raise HTTPException(status_code=422, detail=detail)
    return response


def render_face_thumb(library_id: str, library_root: Path, info, size: int):
    """Crop one face to a JPEG response. Returns (status, response): "ok" with a
    response, or "missing" (source file gone), "undecodable" (file present but the
    frame cannot be decoded) or "crop_failed" (bad bbox) with None. Callers that
    can fall back to another face (the People card thumbnail) key off the status."""
    cache_dir = face_thumb_cache_dir() / library_id
    cache_key = _face_thumb_cache_key(info.path, info.frame_no, info.bbox, size)
    cache_path = cache_dir / f"{cache_key}.jpg"
    if cache_path.exists():
        return "ok", FileResponse(cache_path, media_type="image/jpeg", headers=_THUMB_CACHE_HEADERS)

    abs_path = library_root / info.path
    # Some older rows label a still image "photo"; the decoder only knows "image".
    kind = "image" if info.kind == "photo" else info.kind
    try:
        if not abs_path.exists():
            return "missing", None
        frame = load_frame(abs_path, kind, info.frame_no)
    # A network drive that drops mid-read (WinError 1117): out of reach for now, like a missing file.
    except OSError:
        return "missing", None
    if frame is None:
        return "undecodable", None

    try:
        import cv2

        h, w = frame.shape[:2]
        x1, y1, x2, y2 = info.bbox

        # Expand bbox 25% each side for context
        fw = x2 - x1
        fh = y2 - y1
        pad_w = fw * 0.25
        pad_h = fh * 0.25
        x1 = max(0.0, x1 - pad_w)
        y1 = max(0.0, y1 - pad_h)
        x2 = min(float(w), x2 + pad_w)
        y2 = min(float(h), y2 + pad_h)

        crop = frame[int(y1):int(y2), int(x1):int(x2)]
        if crop.size == 0:
            raise ValueError("Empty crop")

        # Resize so the longest edge is `size`
        ch, cw = crop.shape[:2]
        scale = size / max(ch, cw)
        new_w = max(1, int(cw * scale))
        new_h = max(1, int(ch * scale))
        crop = cv2.resize(crop, (new_w, new_h), interpolation=cv2.INTER_AREA)

        ok, buf = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 85])
        if not ok:
            raise ValueError("JPEG encode failed")
        jpeg_bytes = bytes(buf)
    except Exception:
        return "crop_failed", None

    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = cache_path.with_suffix(".tmp")
        tmp_path.write_bytes(jpeg_bytes)
        tmp_path.replace(cache_path)  # atomic — a concurrent request never sees a half-written file
    except OSError:
        pass  # cache is an optimization, not a correctness requirement — serve the thumbnail regardless

    return "ok", StreamingResponse(io.BytesIO(jpeg_bytes), media_type="image/jpeg", headers=_THUMB_CACHE_HEADERS)
