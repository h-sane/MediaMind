"""Regenerate the app's icons and tiles from the MediaMind logo (docs/brand).

Every PNG under winui-frontend/Files/src/Files.App/Assets/AppTiles (Dev, Preview,
Release, and their high-contrast folders) is redrawn at its own size, and each
Logo.ico gets every size it held before. The logo is placed where the old picture
sat in the file (same box, same centre), so tiles, splash screen and taskbar
icons keep their layout. File names and sizes never change, so the manifest needs
no edit.

Badge and high-contrast files are one-colour silhouettes, as Windows asks:
white for badges and contrast-black, black for contrast-white.

Needs Pillow and cairosvg (a dev-only tool, not a dependency of the app):
    python -m pip install pillow cairosvg
    python scripts/make_app_icons.py
"""
from __future__ import annotations

import io
from pathlib import Path

import cairosvg
from PIL import Image, ImageChops

ROOT = Path(__file__).resolve().parents[1]
LOGO = ROOT / "docs" / "brand" / "mediamind-logo.svg"
TILES = ROOT / "winui-frontend" / "Files" / "src" / "Files.App" / "Assets" / "AppTiles"
ASPECT = 176 / 148  # width / height of the logo's viewBox
ICO_SIZES = [16, 20, 24, 30, 32, 36, 40, 48, 60, 64, 72, 80, 96, 256]


def colour(w: int, h: int) -> Image.Image:
    png = cairosvg.svg2png(url=str(LOGO), output_width=w, output_height=h)
    return Image.open(io.BytesIO(png)).convert("RGBA")


def silhouette(w: int, h: int, fill: tuple[int, int, int]) -> Image.Image:
    """The logo in one colour: blade edges and the lens hole become transparent."""
    art = colour(w, h)
    r, g, b, a = art.split()
    light = Image.merge("RGB", (r, g, b)).convert("L").point(
        lambda v: max(0, min(255, int((v - 30) * 255 / 60))))
    out = Image.new("RGBA", (w, h), fill + (255,))
    out.putalpha(ImageChops.multiply(a, light))
    return out


def art_for(path: Path, w: int, h: int) -> Image.Image:
    name = path.name
    if "contrast-white" in name:
        return silhouette(w, h, (0, 0, 0))
    if "contrast-black" in name or name.startswith("BadgeLogo"):
        return silhouette(w, h, (255, 255, 255))
    return colour(w, h)


def old_box(img: Image.Image) -> tuple[int, int, int, int]:
    """Where the old picture sat, ignoring faint shadow pixels."""
    alpha = img.convert("RGBA").getchannel("A").point(lambda v: 255 if v > 40 else 0)
    return alpha.getbbox() or (0, 0, img.width, img.height)


def redraw(path: Path) -> None:
    old = Image.open(path)
    W, H = old.size
    x0, y0, x1, y1 = old_box(old)
    bw, bh = x1 - x0, y1 - y0
    if bw / bh > ASPECT:
        h = bh
        w = round(h * ASPECT)
    else:
        w = bw
        h = round(w / ASPECT)
    w, h = max(1, min(w, W)), max(1, min(h, H))
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    left = int(round(cx - w / 2))
    top = int(round(cy - h / 2))
    left = max(0, min(left, W - w))
    top = max(0, min(top, H - h))
    canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    canvas.alpha_composite(art_for(path, w, h), (left, top))
    canvas.save(path, optimize=True)


def ico(path: Path) -> None:
    frames = []
    for s in ICO_SIZES:
        h = round(s / ASPECT)
        frame = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        frame.alpha_composite(colour(s, h), (0, (s - h) // 2))
        frames.append(frame)
    frames[-1].save(path, format="ICO", sizes=[(s, s) for s in ICO_SIZES],
                    append_images=frames[:-1])


def main() -> None:
    pngs = sorted(TILES.rglob("*.png"))
    for p in pngs:
        redraw(p)
    icos = sorted(TILES.rglob("Logo.ico"))
    for p in icos:
        ico(p)
    print(f"redrew {len(pngs)} PNG files and {len(icos)} .ico files under {TILES.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
