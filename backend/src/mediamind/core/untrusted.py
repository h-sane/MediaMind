"""Limits on what a media file can make the decoders do. A folder MediaMind watches receives files
from anyone: a PostScript file named .jpg would start Ghostscript, and a playlist named .mp4 would
open whatever it lists, network paths included. Applied once, when the package is imported."""

from __future__ import annotations

import ctypes
import os

from PIL import Image

IMAGE_FORMATS = frozenset({"BMP", "GIF", "JPEG", "MPO", "PNG", "TIFF", "WEBP", "AVIF", "HEIF", "ICO", "PPM"})

# FFmpeg container names for the video extensions the scanner accepts; no playlist or script formats.
VIDEO_FORMATS = "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mpeg,mpegts,mpegvideo,asf,flv,ogg,h264,hevc,m4v"


def restrict_decoders() -> None:
    Image.init()
    for name in list(Image.OPEN):
        if name not in IMAGE_FORMATS:
            del Image.OPEN[name]
            if name in Image.ID:
                Image.ID.remove(name)
    # Read by OpenCV at every open. setdefault: a value the user set wins.
    name = "OPENCV_FFMPEG_CAPTURE_OPTIONS"
    value = os.environ.setdefault(name, f"format_whitelist;{VIDEO_FORMATS}")
    if os.name == "nt":
        # OpenCV's FFmpeg plugin reads the old msvcrt environment, which os.environ never reaches.
        ctypes.cdll.msvcrt._putenv_s(name.encode(), value.encode())
