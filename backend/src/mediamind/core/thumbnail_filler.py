"""Makes the thumbnails no one has asked for yet, so that a page opened for the first time does
not wait on a vault. Files of named people first. It stops for any job (`busy`) and waits while a
page waits for an answer."""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from mediamind.core import drives, foreground, thumbnails
from mediamind.core.scanner import KIND_VIDEO, MEDIA_KINDS
from mediamind.store import file_lookup

logger = logging.getLogger("mediamind.thumbnail_filler")

SIZE = 256  # what every grid asks for
START_SECONDS = 30.0
AGAIN_SECONDS = 15 * 60.0
BATCH = 8
TOLD_SECONDS = 30.0
# Batches in a row with nothing made: the drive is away or locked. Left alone until the next round.
GIVE_UP = 3


class Filler:
    def __init__(self, busy=lambda: False) -> None:
        self._busy = busy
        self._stop = threading.Event()
        self._unreadable: set[tuple[str, str]] = set()  # damaged files: not tried again this run
        self._one_video = threading.Lock()  # the screen's own videos keep the other openings

    def start(self) -> None:
        threading.Thread(target=self._run, name="thumbnail-filler", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        wait = START_SECONDS
        while not self._stop.wait(wait):
            try:
                self.round()
            except Exception:
                logger.exception("Making thumbnails ahead stopped; it is tried again later")
            wait = AGAIN_SECONDS

    def missing(self) -> dict[str, list]:
        """By drive root: the files with no kept thumbnail."""
        with foreground.behind_pages():
            rows = file_lookup.all_media(tuple(MEDIA_KINDS))
        names = thumbnails.kept_names()
        todo: dict[str, list] = {}
        for r in rows:
            name = r["path"].rpartition("/")[2]
            keys = thumbnails.cache_keys(name, r["kind"], SIZE, r["size"], r["mtime"], r["content_hash"])
            if (r["root"], r["path"]) not in self._unreadable and not thumbnails.is_kept(keys, names):
                todo.setdefault(r["root"], []).append(r)
        return todo

    def _make(self, r) -> bool | None:
        """True made, False the file is damaged, None it could not be reached."""
        path = Path(r["root"]) / r["path"]
        try:
            if path.stat().st_size != r["size"]:
                return False  # changed since it was read: made when it is asked for
        except OSError:
            return None
        video = r["kind"] == KIND_VIDEO
        if video:
            self._one_video.acquire()
        try:
            data = thumbnails.media_thumbnail_jpeg(path, r["kind"], SIZE, content_hash=r["content_hash"])
        finally:
            if video:
                self._one_video.release()
        return data is not None

    def _calm(self) -> bool:
        """Waits for jobs and pages. False when the app closes."""
        while not self._stop.is_set() and self._busy():
            self._stop.wait(1.0)
        foreground.wait_for_pages()
        return not self._stop.is_set()

    def round(self) -> int:
        """Every drive once. The number made."""
        todo = self.missing()
        total = sum(map(len, todo.values()))
        if not total:
            return 0
        logger.info("Making %d thumbnails ahead", total)
        made, started = 0, time.monotonic()
        told = started
        for root, files in todo.items():
            empty = 0
            with ThreadPoolExecutor(drives.read_workers(Path(root)), thread_name_prefix="thumbnail-filler") as pool:
                for at in range(0, len(files), BATCH):
                    if not self._calm():
                        return made
                    batch = files[at:at + BATCH]
                    done = list(pool.map(self._make, batch))
                    self._unreadable.update((r["root"], r["path"]) for r, ok in zip(batch, done) if ok is False)
                    made += done.count(True)
                    empty = 0 if True in done else empty + 1
                    if empty >= GIVE_UP and None in done:
                        logger.info("A drive does not answer: %d of its files are left for later", len(files) - at)
                        break
                    if time.monotonic() - told >= TOLD_SECONDS:
                        told = time.monotonic()
                        logger.info("Thumbnails made ahead: %d of %d", made, total)
        logger.info("Thumbnails made ahead: %d of %d in %.0f s", made, total, time.monotonic() - started)
        return made
