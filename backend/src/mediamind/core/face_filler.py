"""Face pictures made ahead, so a page does not have to open a file to show a face.

A scan keeps one for every face it finds (engine.extract_file_faces). This makes the ones that are
missing: faces found before that was so. One opening of a file makes all its faces, what pages
show first (file_lookup.faces_in_order). Run by the thumbnail filler, after the file thumbnails,
so it waits for jobs and pages as that does."""

from __future__ import annotations

import logging
import os
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from mediamind.config import face_thumb_cache_dir
from mediamind.core import drives, face_pictures, foreground, loaders
from mediamind.core.reachability import is_root_reachable
from mediamind.core.scanner import KIND_VIDEO
from mediamind.store import file_lookup

logger = logging.getLogger(__name__)

# Files between two looks at whether someone is waiting.
BATCH = 6
TOLD_SECONDS = 30.0
GIVE_UP = 3


def missing() -> dict[str, list[dict]]:
    """By drive root: the files with a face that has no kept picture, in the order pages want them."""
    with foreground.behind_pages():
        rows = file_lookup.faces_in_order()
    folder = face_thumb_cache_dir() / face_pictures.BY_CONTENT
    names = set(os.listdir(folder)) if folder.is_dir() else set()
    files: dict[str, dict] = {}
    for r in rows:
        bbox = (r["bbox_x1"], r["bbox_y1"], r["bbox_x2"], r["bbox_y2"])
        if any(f"{face_pictures.cache_key(r['content_hash'], r['frame_no'], bbox, s)}.jpg" in names
               for s in face_pictures.KEPT_SIZES):
            continue
        item = files.setdefault(r["content_hash"], {
            "root": r["root"], "path": r["path"], "kind": r["kind"], "size": r["size"],
            "content_hash": r["content_hash"], "faces": {}})
        item["faces"].setdefault(r["frame_no"], []).append(bbox)
    todo: dict[str, list[dict]] = {}
    for item in files.values():
        todo.setdefault(item["root"], []).append(item)
    return todo


def make(item: dict) -> bool | None:
    """True made, False the file cannot be read, None its drive does not answer."""
    from mediamind.core.faces.engine import load_video_frames

    path = Path(item["root"]) / item["path"]
    try:
        if path.stat().st_size != item["size"]:
            return False  # changed since it was read
        if item["kind"] == KIND_VIDEO:
            # The scans' openings, so the screen's own stay free.
            frames = load_video_frames(path, list(item["faces"]), opens=loaders.SCAN_VIDEO_OPENS)
        else:
            frames = ((n, frame) for n in item["faces"]
                      if (frame := face_pictures.decode(path, item["kind"], n)) is not None)
        made = False
        for frame_no, frame in frames:
            face_pictures.crops_of_frame("", "", frame_no, frame, item["faces"][frame_no],
                                         face_pictures.TILE_SIZE, item["content_hash"])
            made = True
        return made
    except OSError:
        return False if is_root_reachable(path.parent) else None
    except Exception:
        logger.warning("A face picture could not be made", exc_info=True)
        return False


NETWORK_FLOOR_BYTES = 10 * 1024**3


def fill(calm, stop, skipped: set[str], low_disk: int) -> int:
    """Every drive once. `calm` waits for jobs and pages and is False when the app closes. The
    number of files done."""
    todo = missing()
    total = sum(map(len, todo.values()))
    if not total:
        return 0
    logger.info("Making face pictures ahead for %d files", total)
    done, started = 0, time.monotonic()
    told = started
    for root, files in sorted(todo.items(), key=lambda t: -drives.read_workers(Path(t[0]))):
        files = [f for f in files if f["content_hash"] not in skipped]
        empty = 0
        # Reading a network or cloud drive fills the system disk with its cache.
        floor = max(low_disk, NETWORK_FLOOR_BYTES) if drives.read_workers(Path(root)) == 3 else low_disk
        with ThreadPoolExecutor(min(2, drives.read_workers(Path(root))), thread_name_prefix="face-filler") as pool:
            for at in range(0, len(files), BATCH):
                if stop.is_set() or not calm():
                    return done
                if shutil.disk_usage(face_thumb_cache_dir()).free < floor:
                    logger.info("Little disk space left: %d files of a drive are not read ahead", len(files) - at)
                    break
                batch = files[at:at + BATCH]
                results = list(pool.map(make, batch))
                skipped.update(f["content_hash"] for f, ok in zip(batch, results) if ok is False)
                done += results.count(True)
                empty = 0 if any(r is not None for r in results) else empty + 1
                if empty >= GIVE_UP:
                    logger.info("A drive does not answer: %d of its files are left for later", len(files) - at)
                    break
                if time.monotonic() - told >= TOLD_SECONDS:
                    told = time.monotonic()
                    logger.info("Face pictures made ahead: %d of %d files", done, total)
    logger.info("Face pictures made ahead: %d of %d files in %.0f s", done, total, time.monotonic() - started)
    return done
