"""Collages for the Studio: several pictures on one canvas, saved as a new JPEG.
Videos use the same layouts and are saved as an MP4 (core/video_collage.py).

The live preview and the saved file come from the same code, so what you see is what is saved.
Layouts (the first is Collage-Maker's, the tool this replaces):
- row: side by side at one shared height (the tallest picture's); nothing is cropped.
- column: stacked at one shared width (the widest picture's); nothing is cropped.
- grid: equal cells, `columns` across (0 = as square as possible). `fill` crops each picture
  to fill its cell; otherwise the whole picture is shown on the background colour.
`border` is the space between pictures and around the edge, in percent of a picture's size.
A collage never replaces a file: it is saved as the next free collage_NNN.jpg.
"""

from __future__ import annotations

import io
import logging
import math
import time
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

LAYOUTS = ("row", "column", "grid")
MAX_SIDE = 12_000  # a saved collage's longest side; five 4K photos in a row stay a few hundred MB in memory
JPEG_QUALITY = 92


class CollageError(ValueError):
    """A picture that can't be used, or a request that makes no collage."""


@dataclass(frozen=True)
class Spec:
    layout: str = "row"
    columns: int = 0
    border: float = 0.0
    background: str = "#FFFFFF"
    fill: bool = True


@dataclass(frozen=True)
class Placement:
    x: float
    y: float
    w: float
    h: float
    crop: bool


def plan(sizes: list[tuple[int, int]], spec: Spec) -> tuple[float, float, list[Placement]]:
    """Canvas width, height and where each picture goes, at the pictures' own scale."""
    if not sizes:
        raise CollageError("add at least one picture")
    if spec.layout not in LAYOUTS:
        raise CollageError(f"unknown layout {spec.layout!r}")
    border = max(0.0, min(spec.border, 25.0)) / 100

    if spec.layout == "row":
        height = max(h for _, h in sizes)
        gap = border * height
        widths = [w * height / h for w, h in sizes]
        places, x = [], gap
        for w in widths:
            places.append(Placement(x, gap, w, height, False))
            x += w + gap
        return x, height + 2 * gap, places

    if spec.layout == "column":
        width = max(w for w, _ in sizes)
        gap = border * width
        heights = [h * width / w for w, h in sizes]
        places, y = [], gap
        for h in heights:
            places.append(Placement(gap, y, width, h, False))
            y += h + gap
        return width + 2 * gap, y, places

    n = len(sizes)
    cols = min(spec.columns if spec.columns > 0 else math.ceil(math.sqrt(n)), n)
    rows = math.ceil(n / cols)
    aspects = sorted(w / h for w, h in sizes)
    cell_w = sorted(w for w, _ in sizes)[n // 2]
    cell_h = cell_w / aspects[n // 2]
    gap = border * min(cell_w, cell_h)
    width, height = cols * cell_w + (cols + 1) * gap, rows * cell_h + (rows + 1) * gap
    places = []
    for i, (w, h) in enumerate(sizes):
        row, col = divmod(i, cols)
        in_row = min(cols, n - row * cols)
        left = gap + (cols - in_row) * (cell_w + gap) / 2  # a short last row is centred
        x, y = left + col * (cell_w + gap), gap + row * (cell_h + gap)
        if spec.fill:
            places.append(Placement(x, y, cell_w, cell_h, True))
        else:
            scale = min(cell_w / w, cell_h / h)
            pw, ph = w * scale, h * scale
            places.append(Placement(x + (cell_w - pw) / 2, y + (cell_h - ph) / 2, pw, ph, False))
    return width, height, places


def _open(path: Path, max_side: int):
    from PIL import Image, ImageOps

    from mediamind.core import video_collage  # it uses this module's layout

    if video_collage.is_moving(path):  # the preview of a video collage shows one still of each
        return video_collage.still(path, max_side)
    try:
        # Closed before returning: an open handle would stop the original being deleted afterwards.
        with Image.open(path) as source:
            source.draft("RGB", (max_side, max_side))  # JPEGs decode at a fraction of their size for a preview
            im = ImageOps.exif_transpose(source)
            if im.mode in ("RGBA", "LA", "P"):
                im = im.convert("RGBA")
                flat = Image.new("RGB", im.size, "white")
                flat.paste(im, mask=im.getchannel("A"))
                return flat
            return im.convert("RGB")
    except (OSError, ValueError) as exc:
        raise CollageError(f"{path.name} can't be read as a picture ({exc})") from exc


def boxes(sizes: list[tuple[int, int]], spec: Spec, max_side: int) -> tuple[int, int, list[tuple[int, int, int, int, bool]]]:
    """`plan` in whole pixels, at most `max_side` long: canvas size and (left, top, w, h, crop) each."""
    width, height, places = plan(sizes, spec)
    scale = min(1.0, max_side / max(width, height))
    out = []
    for p in places:
        left, top = round(p.x * scale), round(p.y * scale)
        w, h = max(1, round((p.x + p.w) * scale) - left), max(1, round((p.y + p.h) * scale) - top)
        out.append((left, top, w, h, p.crop))
    return max(1, round(width * scale)), max(1, round(height * scale)), out


def render(paths: list[Path], spec: Spec, max_side: int = MAX_SIDE):
    """The collage as a PIL image whose longest side is at most `max_side`."""
    from PIL import Image, ImageColor, ImageOps

    try:
        background = ImageColor.getrgb(spec.background)
    except ValueError as exc:
        raise CollageError(f"unknown colour {spec.background!r}") from exc
    images = [_open(p, max_side) for p in paths]
    width, height, places = boxes([im.size for im in images], spec, max_side)
    canvas = Image.new("RGB", (width, height), background)
    for im, (left, top, w, h, crop) in zip(images, places):
        tile = ImageOps.fit(im, (w, h), Image.LANCZOS) if crop else im.resize((w, h), Image.LANCZOS)
        canvas.paste(tile, (left, top))
    return canvas


def jpeg_bytes(image) -> bytes:
    out = io.BytesIO()
    image.save(out, "JPEG", quality=JPEG_QUALITY, optimize=True)
    return out.getvalue()


def save(paths: list[Path], spec: Spec, folder: Path | None = None) -> Path:
    """Render at full size into `folder` (the first picture's) as the next free collage_NNN.jpg."""
    if len(paths) < 2:
        raise CollageError("a collage needs at least two pictures")
    from mediamind.core import video_collage

    if any(video_collage.is_moving(p) for p in paths):  # it would save their stills as a picture
        raise CollageError("videos make a video collage, not a picture")
    started = time.monotonic()
    image = render(paths, spec)
    data = jpeg_bytes(image)
    folder = folder or paths[0].parent
    for number in range(1, 10_000):
        target = folder / f"collage_{number:03d}.jpg"
        try:
            # "x": create only, so an existing file is never replaced, even by a racing save.
            with open(target, "xb") as fh:
                fh.write(data)
        except FileExistsError:
            continue
        logger.info(
            "studio: saved collage %s (%dx%d, %s, %d pictures, %.1f MB) in %.1fs",
            target, image.width, image.height, spec.layout, len(paths), len(data) / 1024**2, time.monotonic() - started,
        )
        return target
    raise CollageError(f"{folder} already has 9,999 collages")
