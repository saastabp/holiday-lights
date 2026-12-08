"""Test photos made with Pillow, including one carrying GPS, a comment and an orientation tag."""

from __future__ import annotations

import io

from PIL import Image

EXIF_MAKE = 0x010F
EXIF_ORIENTATION = 0x0112
EXIF_GPS_IFD = 0x8825
# EXIF orientation 6: the camera was turned, so viewers rotate the pixels 90 degrees clockwise.
ROTATE_90_CW = 6
GPS_KAUAI = {1: "N", 2: (22.0, 4.0, 30.0), 3: "W", 4: (159.0, 19.0, 10.0)}
COMMENT = b"SENTINEL-JPEG-COMMENT"


def jpeg(width: int = 640, height: int = 480, *, gps: bool = False, orientation: int | None = None) -> bytes:
    """Return a noisy (so not tiny) JPEG, optionally with GPS, a comment and an orientation tag."""
    image = Image.effect_noise((width, height), 64).convert("RGB")
    exif = Image.Exif()
    exif[EXIF_MAKE] = "TestCam"
    if gps:
        exif[EXIF_GPS_IFD] = GPS_KAUAI
    if orientation is not None:
        exif[EXIF_ORIENTATION] = orientation
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", exif=exif, comment=COMMENT, quality=90)
    return buffer.getvalue()


def png(width: int = 64, height: int = 64) -> bytes:
    """Return a PNG, which the processor must refuse."""
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (200, 30, 30)).save(buffer, "PNG")
    return buffer.getvalue()


def opened(data: bytes) -> Image.Image:
    """Open image bytes for inspection."""
    image = Image.open(io.BytesIO(data))
    image.load()
    return image
