"""Face crops and outlined frames for Who's who: one picture decoded once, not once per face
(docs/WHOS_WHO_SPEED.md).

A review question shows the whole picture (outlined) and a bubble for each face in it, and
the client asks for all of them at once. Each used to decode the picture on its own: a photo
is 60-90 ms to decode, a video frame up to a third of a second, so six bubbles and a preview
were seven decodes fighting over the same few cores. Here:

  - asking for one face's crop decodes the picture once, under a lock for that file, and keeps
    a crop of every face in that frame at that size; the other bubbles wait for it and then
    read their crop from the cache;
  - when the client asks who is in a question's file, the next questions' pictures and bubbles
    are made in the background (one at a time, so the question on screen keeps the cores), so
    moving on finds them ready.

The crops and frames are the same bytes as before and kept in the same cache (app data,
off-drive), keyed by what makes the pixels (path, frame, box, size).
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from mediamind.config import face_thumb_cache_dir

logger = logging.getLogger(__name__)

BUBBLE_SIZE = 128  # FileFacesViewModel's bubbles
TILE_SIZE = 192  # a face in a grid (the person page, Who's who)
KEPT_SIZES = (TILE_SIZE, 256, BUBBLE_SIZE)  # any of these answers for another: the app scales it
BY_CONTENT = "by-content"  # crops filed by what the file holds, not by where it lies
FRAME_SIZE = 1600  # the review's picture (MediaMindApiClient.FrameAsync)
AHEAD = 3  # questions made ready after the one asked about

_locks_guard = threading.Lock()
_locks: dict[str, threading.Lock] = {}
_ahead = ThreadPoolExecutor(max_workers=1, thread_name_prefix="face-pictures")
_now = ThreadPoolExecutor(max_workers=2, thread_name_prefix="face-pictures-now")
_latest: dict[str, int] = {}  # library -> the face whose file is on screen
_queued: OrderedDict[tuple[str, int], None] = OrderedDict()  # (library, face) made ready or on the way
_queues: dict[str, list[int]] = {}  # library -> the review's question faces, in its order
_queue_pos: dict[str, dict[int, int]] = {}


def cache_key(path: str, frame_no: int, bbox, size: int) -> str:
    """Keyed by the face's actual crop inputs (file path, frame, bbox, size),
    not `faces.id` — a rescan deletes and reinserts `faces` rows, so the same
    id can be reused for an entirely different face after a rescan. Keying by
    id would risk serving a stale cached crop for the wrong face forever;
    keying by what actually determines the pixels means a same-face id churn
    across rescans still hits the same cache entry (a feature, not a bug)."""
    raw = f"{path}|{frame_no}|{bbox[0]:.2f},{bbox[1]:.2f},{bbox[2]:.2f},{bbox[3]:.2f}|{size}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def thumb_path(library_id: str, path: str, frame_no: int, bbox, size: int, content_hash: str | None = None) -> Path:
    """Where a face's crop is kept: by what the file holds, so it is the same picture from every
    folder that shows the file and after a move or rename. Without a hash, by folder and path."""
    if content_hash:
        return face_thumb_cache_dir() / BY_CONTENT / f"{cache_key(content_hash, frame_no, bbox, size)}.jpg"
    return face_thumb_cache_dir() / library_id / f"{cache_key(path, frame_no, bbox, size)}.jpg"


def kept_crop(library_id: str, path: str, frame_no: int, bbox, size: int,
              content_hash: str | None = None) -> Path | None:
    """A kept crop that answers for `size` without opening the file: this size, else another; one
    kept by path before still counts."""
    sizes = [size, *(s for s in KEPT_SIZES if s != size)]
    for by in ([content_hash, None] if content_hash else [None]):
        for s in sizes:
            kept = thumb_path(library_id, path, frame_no, bbox, s, by)
            if kept.exists():
                return kept
    return None


def keep_found(content_hash: str | None, faces) -> None:
    """Keep the crops cut while the faces were found (engine.extract_file_faces), so showing one
    never reads the file again."""
    for f in faces:
        if content_hash and f.picture:
            keep(thumb_path("", "", f.frame_no, f.bbox, TILE_SIZE, content_hash), f.picture)


def frame_path(library_id: str, path: str, frame_no: int, bbox, size: int) -> Path:
    return face_thumb_cache_dir() / library_id / f"frame-{cache_key(path, frame_no, bbox, size)}.jpg"


def file_lock(abs_path: Path) -> threading.Lock:
    """One decode of a file at a time: the others wait, then find what it made."""
    key = str(abs_path)
    with _locks_guard:
        if len(_locks) > 512:  # forget idle ones; a held lock stays referenced by its holder
            for k in [k for k, l in _locks.items() if not l.locked()]:
                del _locks[k]
        return _locks.setdefault(key, threading.Lock())


_fresh: list[tuple[tuple[str, int], float, np.ndarray]] = []  # the last two decoded
_FRESH_S = 5.0


def decode(abs_path: Path, kind: str, frame_no: int) -> np.ndarray | None:
    """Read-only for the caller: a picture and the bubbles in it are asked for together, and
    whoever comes second gets the frame the first one decoded."""
    from mediamind.core.faces.engine import load_frame

    key, now = (str(abs_path), frame_no), time.monotonic()
    with _locks_guard:
        for k, at, frame in _fresh:
            if k == key and now - at < _FRESH_S:
                return frame
    # Some older rows label a still image "photo"; the decoder only knows "image".
    frame = load_frame(abs_path, "image" if kind == "photo" else kind, frame_no)
    if frame is not None:
        with _locks_guard:
            _fresh[:] = [*_fresh[-1:], (key, time.monotonic(), frame)]
    return frame


def crop_jpeg(frame: np.ndarray, bbox, size: int) -> bytes | None:
    """The face with a quarter of its size around it, longest edge `size`."""
    try:
        import cv2

        h, w = frame.shape[:2]
        x1, y1, x2, y2 = bbox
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
        return bytes(buf)
    except Exception:
        return None


def frame_jpeg(frame: np.ndarray, bbox, size: int) -> bytes | None:
    """The whole frame, longest edge at most `size`, with the face outlined."""
    import cv2

    frame = frame.copy()  # the same decoded frame may serve other faces
    h, w = frame.shape[:2]
    scale = min(1.0, size / max(h, w))
    if scale < 1.0:
        frame = cv2.resize(frame, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)
    x1, y1, x2, y2 = (int(v * scale) for v in bbox)
    thick = max(2, int(max(frame.shape[:2]) / 300))
    cv2.rectangle(frame, (x1, y1), (x2, y2), (0, 0, 0), thick + 2)
    cv2.rectangle(frame, (x1, y1), (x2, y2), (80, 220, 255), thick)
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 88])
    return buf.tobytes() if ok else None


def keep(path: Path, data: bytes) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{os.getpid()}-{threading.get_ident()}.tmp")
        tmp.write_bytes(data)
        tmp.replace(path)  # atomic — a concurrent request never sees a half-written file
    except OSError:
        pass  # cache is an optimization, not a correctness requirement


def crops_of_frame(library_id: str, path: str, frame_no: int, frame: np.ndarray, boxes, size: int,
                   content_hash: str | None = None) -> None:
    """Keep a crop of every face of this frame at `size` (the bubbles of one question)."""
    for bbox in boxes:
        out = thumb_path(library_id, path, frame_no, bbox, size, content_hash)
        if kept_crop(library_id, path, frame_no, bbox, size, content_hash) is None and (data := crop_jpeg(frame, bbox, size)) is not None:
            keep(out, data)


# --- the next questions, made ready ahead ------------------------------------------------------

def remember_queue(library_id: str, questions: list[tuple[int, int]]) -> None:
    """The review's questions, (face, person) in the server's order (GET pending), put in the
    order the review asks them: grouped by person, the person with most questions first, then by
    person id (TeachReviewViewModel.Load)."""
    counts: dict[int, int] = {}
    for _, person in questions:
        counts[person] = counts.get(person, 0) + 1
    face_ids = [f for f, _ in sorted(questions, key=lambda q: (-counts[q[1]], q[1]))]
    with _locks_guard:
        _queues[library_id] = list(face_ids)
        _queue_pos[library_id] = {f: i for i, f in enumerate(face_ids)}


def prepare_now(library_id: str, root: Path, face_id: int) -> None:
    """The file on screen: its bubbles from one opening of it, not one for each. A file already
    moved past is left alone."""
    _latest[library_id] = face_id

    def run() -> None:
        if _latest.get(library_id) == face_id:
            _prepare(library_id, root, face_id)

    _now.submit(run)


def prepare_after(library_id: str, root: Path, face_id: int) -> None:
    """The client is on the question about `face_id`: make the next ones' pictures and bubbles."""
    with _locks_guard:
        queue, pos = _queues.get(library_id), _queue_pos.get(library_id, {})
        if not queue or face_id not in pos:
            return
        nxt = queue[pos[face_id] + 1: pos[face_id] + 1 + AHEAD]
        todo = []
        for f in nxt:
            if (library_id, f) in _queued:
                continue
            _queued[(library_id, f)] = None
            todo.append(f)
        while len(_queued) > 4096:
            _queued.popitem(last=False)
    for f in todo:
        _ahead.submit(_prepare, library_id, root, f)


def _prepare(library_id: str, root: Path, face_id: int) -> None:
    try:
        prepare(library_id, root, face_id)
    except Exception:  # a file gone, a drive out of reach: the client's own ask will say so
        logger.debug("making face %d's pictures ready failed", face_id, exc_info=True)


def prepare(library_id: str, root: Path, face_id: int) -> None:
    """What the review shows for the question about `face_id`: its picture outlined (photos; a
    video plays itself) and a bubble for each face in the file."""
    from mediamind.core.faces.engine import load_video_frames
    from mediamind.core.faces.in_file import faces_in_file
    from mediamind.store.db import open_library_db

    conn = open_library_db(root)
    try:
        asked = conn.execute(
            """SELECT f.file_id, f.frame_no, f.bbox_x1, f.bbox_y1, f.bbox_x2, f.bbox_y2, fi.path, fi.kind, fi.content_hash
               FROM main.faces f JOIN files fi ON fi.id = f.file_id WHERE f.id = ?""", (face_id,)).fetchone()
        if asked is None:
            return
        listed = faces_in_file(conn, face_id) or {"faces": []}
        shown = [f["face_id"] for f in listed["faces"]]
        faces = conn.execute(
            "SELECT id, frame_no, bbox_x1, bbox_y1, bbox_x2, bbox_y2 FROM main.faces WHERE file_id = ?",
            (asked["file_id"],)).fetchall()
    finally:
        conn.close()
    box = {r["id"]: (r["bbox_x1"], r["bbox_y1"], r["bbox_x2"], r["bbox_y2"]) for r in faces}
    frame_of = {r["id"]: r["frame_no"] for r in faces}
    path, kind, content_hash = asked["path"], asked["kind"], asked["content_hash"]
    asked_box = (asked["bbox_x1"], asked["bbox_y1"], asked["bbox_x2"], asked["bbox_y2"])

    # frame -> what to make from it
    wanted: dict[int, list] = {}
    if kind != "video" and not frame_path(library_id, path, asked["frame_no"], asked_box, FRAME_SIZE).exists():
        wanted.setdefault(asked["frame_no"], []).append(("frame", asked_box))
    for f in shown:
        if f in box and kept_crop(library_id, path, frame_of[f], box[f], BUBBLE_SIZE, content_hash) is None:
            wanted.setdefault(frame_of[f], []).append(("bubble", box[f]))
    if not wanted:
        return
    abs_path = root / path
    if not abs_path.exists():
        return
    with file_lock(abs_path):
        if kind == "video":
            frames = load_video_frames(abs_path, list(wanted))
        else:
            frames = ((n, frame) for n in wanted if (frame := decode(abs_path, kind, n)) is not None)
        for frame_no, frame in frames:
            for what, bbox in wanted[frame_no]:
                if what == "frame":
                    out = frame_path(library_id, path, frame_no, bbox, FRAME_SIZE)
                    if not out.exists() and (data := frame_jpeg(frame, bbox, FRAME_SIZE)) is not None:
                        keep(out, data)
            crops_of_frame(library_id, path, frame_no, frame,
                           [box[i] for i, n in frame_of.items() if n == frame_no], TILE_SIZE, content_hash)
