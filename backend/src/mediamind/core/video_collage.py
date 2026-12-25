"""Video collages for the Studio: several videos playing together, saved as a new MP4.

The layout is the picture collage's (`collage.plan`), and the preview is one still of each video
drawn by `collage.render`, so it matches the saved file. The collage runs as long as its longest
video. Sound is one track, from the first video in the given order that has any (copies of one
video carry the same sound, so nothing is mixed). It never replaces a file: it is written under a
`.part` name and saved as the next free collage_NNN.mp4.
"""

from __future__ import annotations

import logging
import math
import time
import uuid
from fractions import Fraction
from functools import lru_cache
from pathlib import Path

import numpy as np

from mediamind.core import collage, people_export
from mediamind.core.scanner import KIND_GIF, KIND_VIDEO, kind_of

logger = logging.getLogger(__name__)

MAX_SIDE = 3840  # wider than this and many players refuse H.264
MAX_VIDEOS = 9  # every video is decoded at once
MAX_FPS = 60.0
AUDIO_RATE = 48_000


def is_moving(path: Path) -> bool:
    return kind_of(path) in (KIND_VIDEO, KIND_GIF)


def moment(t: float, length: float) -> float | None:
    """Which second of a video `length` seconds long is on screen `t` seconds into the collage.
    A shorter video has ended once t > length. None leaves its place empty."""
    # TODO(human): what should a video that has ended show? This holds its last frame.
    return min(t, length)


def check(paths: list[Path]) -> None:
    """Refuse a request that can't make a video collage, before any work starts."""
    if not 2 <= len(paths) <= MAX_VIDEOS:
        raise collage.CollageError(f"a video collage takes 2 to {MAX_VIDEOS} videos")
    for p in paths:
        if not is_moving(p):
            raise collage.CollageError("a collage is made of pictures or of videos, not both")


def _upright(frame) -> np.ndarray:
    """The frame as BGR pixels, the way a player shows it."""
    from av.video.reformatter import Colorspace

    # HD video is BT.709; guessing 601 for it shifts the colours.
    hd = frame.colorspace == 1 or (frame.colorspace != 5 and frame.height >= 720)
    space = Colorspace.ITU709 if hd else Colorspace.ITU601
    image = frame.reformat(format="bgr24", src_colorspace=space).to_ndarray()
    # ponytail: pixels are taken as square; honour sample_aspect_ratio if old DVD rips turn up.
    return np.ascontiguousarray(np.rot90(image, (frame.rotation // 90) % 4))


class _Clip:
    """One video being read forwards: `at(t)` is the frame on screen t seconds in."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.failed = ""
        self._con = None
        try:
            self._open()
            stream = self._con.streams.video[0]
            self.rate = float(stream.average_rate or 30)
            self.sound = bool(self._con.streams.audio)
            self.length = _seconds(self._con, stream)
            if self._now is None:
                raise ValueError("it has no picture")
        except Exception as exc:
            self.close()
            raise collage.CollageError(f"{path.name} can't be read as a video ({exc})") from exc

    def _open(self) -> None:
        import av

        self.close()
        self._con = av.open(str(self.path))
        stream = self._con.streams.video[0]
        stream.thread_type = "AUTO"
        self._base = float((stream.start_time or 0) * stream.time_base)
        self._frames = self._con.decode(stream)
        self._count = 0
        self._shown = 0.0
        self._now = self._read()
        self._next = self._read()

    def _read(self):
        """(seconds, frame), or None at the end. A video damaged part way ends there."""
        try:
            frame = next(self._frames, None)
        except Exception as exc:
            logger.warning("studio: %s stops after %d frames: %s", self.path.name, self._count, exc)
            self.failed = f"{self.path.name} is damaged part way, so it stops early"
            return None
        if frame is None:
            return None
        self._count += 1
        seconds = frame.time - self._base if frame.time is not None else (self._count - 1) / 30
        return seconds, frame

    def at(self, t: float):
        if t < self._shown:  # only a video that starts over (see `moment`) goes back
            self._open()
        while self._next is not None and self._next[0] <= t + 1e-3:
            self._now, self._next = self._next, self._read()
        self._shown = t
        return self._now[1]

    def close(self) -> None:
        if self._con is not None:
            self._con.close()
            self._con = None


def _seconds(con, stream) -> float:
    import av

    if con.duration:
        return con.duration / av.time_base
    if stream.duration:
        return float(stream.duration * stream.time_base)
    raise ValueError("its length isn't recorded")


def still(path: Path, max_side: int):
    """One picture of a video, a third of the way in (the start is often black), for the preview."""
    stat = path.stat()
    return _still(path, stat.st_mtime_ns, stat.st_size, max_side)


@lru_cache(maxsize=32)  # every change of a setting draws the preview again
def _still(path: Path, mtime_ns: int, size: int, max_side: int):
    import av
    from PIL import Image

    try:
        with av.open(str(path)) as con:
            stream = con.streams.video[0]
            frame = None
            if con.duration:
                con.seek(con.duration // 3)
                frame = next(con.decode(stream), None)
            if frame is None:
                con.seek(0)
                frame = next(con.decode(stream))
            image = Image.fromarray(_upright(frame)[:, :, ::-1].copy())
    except Exception as exc:
        raise collage.CollageError(f"{path.name} can't be read as a video ({exc})") from exc
    image.thumbnail((max_side, max_side))
    return image


def _tile(image: np.ndarray, w: int, h: int, crop: bool) -> np.ndarray:
    import cv2

    if crop:
        height, width = image.shape[:2]
        scale = max(w / width, h / height)
        cw, ch = max(1, min(width, round(w / scale))), max(1, min(height, round(h / scale)))
        x, y = (width - cw) // 2, (height - ch) // 2
        image = image[y:y + ch, x:x + cw]
    return cv2.resize(image, (w, h), interpolation=cv2.INTER_AREA if image.shape[1] > w else cv2.INTER_LINEAR)


class _Sound:
    """The audio track of one video, copied into the collage up to `length` seconds."""

    def __init__(self, path: Path, out, length: float) -> None:
        import av

        self._con = av.open(str(path))
        self._out = out
        self._stream = out.add_stream("aac", rate=AUDIO_RATE)
        self._stream.layout = "stereo"
        source = self._con.streams.audio[0]
        self._base = float((source.start_time or 0) * source.time_base)
        self._frames = self._con.decode(source)
        self._length = length
        self._path = path
        self.failed = ""
        self._next = self._read()

    def _read(self):
        try:
            return next(self._frames, None)
        except Exception as exc:
            logger.warning("studio: the sound of %s stops early: %s", self._path.name, exc)
            self.failed = f"The sound of {self._path.name} is damaged part way"
            return None

    def up_to(self, t: float) -> None:
        """Write the sound that belongs before t, so it lies beside its picture in the file."""
        while self._next is not None:
            at = self._next.time - self._base if self._next.time is not None else 0.0
            if at >= min(t, self._length):
                return
            self._next.pts = None  # the resampler numbers them itself
            for packet in self._stream.encode(self._next):
                self._out.mux(packet)
            self._next = self._read()

    def finish(self) -> None:
        for packet in self._stream.encode(None):
            self._out.mux(packet)

    def close(self) -> None:
        self._con.close()


def save(paths: list[Path], spec: collage.Spec, ctx=None) -> dict:
    """Render into the first video's folder as the next free collage_NNN.mp4. A cancel through
    `ctx` removes the unfinished file."""
    check(paths)
    started = time.monotonic()
    folder = paths[0].parent
    part = folder / f".collage-{uuid.uuid4().hex[:8]}.mp4.part"
    clips: list[_Clip] = []
    try:
        for p in paths:
            clips.append(_Clip(p))
        logger.info("studio: video collage of %d videos (%s) in %s started", len(clips), spec.layout, folder)
        result = _render(clips, spec, part, ctx)
        if result is None:
            logger.info("studio: video collage cancelled after %.1fs", time.monotonic() - started)
            return {"cancelled": True}
        target = _publish(part, folder)
        logger.info("studio: saved %s (%dx%d, %.1fs long, %.1f MB) in %.1fs", target, result["width"],
                    result["height"], result["seconds"], target.stat().st_size / 1024**2, time.monotonic() - started)
        return {"path": str(target), **result}
    finally:
        for clip in clips:
            clip.close()
        part.unlink(missing_ok=True)


def _render(clips: list[_Clip], spec: collage.Spec, part: Path, ctx) -> dict | None:
    import av
    from av.video.reformatter import Colorspace
    from PIL import ImageColor

    try:
        red, green, blue = ImageColor.getrgb(spec.background)[:3]
    except ValueError as exc:
        raise collage.CollageError(f"unknown colour {spec.background!r}") from exc
    sizes = []
    for clip in clips:
        height, width = _upright(clip.at(0)).shape[:2]
        sizes.append((width, height))
    width, height, boxes = collage.boxes(sizes, spec, MAX_SIDE)
    width, height = width + width % 2, height + height % 2  # H.264 needs even sides
    background = np.full((height, width, 3), (blue, green, red), dtype=np.uint8)

    fps = min(MAX_FPS, max(clip.rate for clip in clips))
    length = max(clip.length for clip in clips)
    total = max(1, math.ceil(length * fps - 1e-6))
    tiles: list[tuple[object, np.ndarray | None]] = [(None, None)] * len(clips)
    last_log = time.monotonic()

    with av.open(str(part), "w", format="mp4") as out:
        video = out.add_stream("libx264", rate=Fraction(fps).limit_denominator(1001))
        video.width, video.height, video.pix_fmt = width, height, "yuv420p"
        video.options = {"crf": "20", "preset": "veryfast"}
        tags = video.codec_context
        tags.colorspace, tags.color_primaries, tags.color_trc, tags.color_range = 1, 1, 1, 1  # BT.709
        first_with_sound = next((c for c in clips if c.sound), None)
        sound = _Sound(first_with_sound.path, out, length) if first_with_sound else None
        try:
            for number in range(total):
                if ctx is not None and ctx.cancelled():
                    return None
                t = number / fps
                canvas = background.copy()
                for i, (clip, (left, top, w, h, crop)) in enumerate(zip(clips, boxes)):
                    second = moment(t, clip.length)
                    if second is None:
                        continue
                    frame = clip.at(second)
                    if tiles[i][0] is not frame:  # a slower or ended video shows the same frame again
                        tiles[i] = (frame, _tile(_upright(frame), w, h, crop))
                    canvas[top:top + h, left:left + w] = tiles[i][1]
                picture = av.VideoFrame.from_ndarray(canvas, format="bgr24").reformat(
                    format="yuv420p", dst_colorspace=Colorspace.ITU709)
                picture.pts = number
                for packet in video.encode(picture):
                    out.mux(packet)
                if sound is not None:
                    sound.up_to(t + 1 / fps)
                if ctx is not None:
                    ctx.report_progress(number + 1, total, "rendering")
                elif time.monotonic() - last_log >= 10:
                    last_log = time.monotonic()
                    logger.info("studio: rendering %d/%d frames", number + 1, total)
            for packet in video.encode(None):
                out.mux(packet)
            if sound is not None:
                sound.finish()
        finally:
            if sound is not None:
                sound.close()
    problems = [c.failed for c in clips if c.failed] + ([sound.failed] if sound and sound.failed else [])
    return {"width": width, "height": height, "seconds": round(length, 3), "videos": len(clips),
            "problem": "; ".join(problems)}


def _publish(part: Path, folder: Path) -> Path:
    for number in range(1, 10_000):
        target = folder / f"collage_{number:03d}.mp4"
        if target.exists():
            continue
        try:
            people_export.place(part, target)
        except people_export.ExportError:
            continue  # taken meanwhile
        return target
    raise collage.CollageError(f"{folder} already has 9,999 collages")
