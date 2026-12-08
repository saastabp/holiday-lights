"""Photo decoding and re-encoding with Pillow: check, decode safely, resize, strip every bit of metadata.

Converting, resizing and stripping metadata are done here, never by Claude (PLAN §7.2). Re-encoding from
pixels drops EXIF (GPS included), comments and colour profiles, and defeats files that are two formats at
once (PLAN §10.5).
"""

from __future__ import annotations

import io
import logging
import warnings
from dataclasses import dataclass

from PIL import Image, ImageOps, UnidentifiedImageError

logger = logging.getLogger(__name__)

# Every JPEG starts with an SOI marker followed by another marker.
JPEG_SIGNATURE = b"\xff\xd8\xff"
PILLOW_JPEG_FORMAT = "JPEG"
# Published sizes and the version Claude sees (PLAN §7.2), as the longest edge in pixels.
FULL_MAX_EDGE_PX = 1600
THUMB_MAX_EDGE_PX = 400
SCREENING_MAX_EDGE_PX = 1024
JPEG_QUALITY = 85
# Pillow's decompression-bomb guard: decoding anything with more pixels than this raises. Uploads are at
# most 2048 px on the long edge (checked separately), so this only stops malformed headers.
MAX_DECODE_PIXELS = 2048 * 2048 * 2

Image.MAX_IMAGE_PIXELS = MAX_DECODE_PIXELS


class ImageRejectedError(Exception):
    """The upload is not a JPEG this app accepts; the message says why, safe to log."""


@dataclass(frozen=True)
class ProcessedPhoto:
    """The re-encoded versions of one photo, all without metadata.

    Parameters
    ----------
    full : bytes
        Published version, at most ``FULL_MAX_EDGE_PX`` on the long edge.
    thumb : bytes
        Published thumbnail, at most ``THUMB_MAX_EDGE_PX``.
    screening : bytes
        The version Claude sees, at most ``SCREENING_MAX_EDGE_PX``.
    width, height : int
        Size of the decoded upload, after rotating it upright.
    """

    full: bytes
    thumb: bytes
    screening: bytes
    width: int
    height: int


def _encode(image: Image.Image, max_edge_px: int) -> bytes:
    """Return a resized copy of an RGB image as a JPEG with no metadata."""
    copy = image.copy()
    copy.thumbnail((max_edge_px, max_edge_px), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    copy.save(buffer, PILLOW_JPEG_FORMAT, quality=JPEG_QUALITY, optimize=True, progressive=True)
    return buffer.getvalue()


def _decode(data: bytes, max_edge_px: int) -> Image.Image:
    """Decode a JPEG upright into a plain RGB image, or raise ImageRejectedError."""
    try:
        with warnings.catch_warnings():
            # A warning means "close to the bomb limit"; treat it as the error it nearly is.
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data), formats=[PILLOW_JPEG_FORMAT]) as opened:
                # The header gives the size before any pixels are decoded.
                if max(opened.size) > max_edge_px:
                    raise ImageRejectedError(f"too_large: {opened.size[0]}x{opened.size[1]} px")
                opened.load()
                upright = ImageOps.exif_transpose(opened)
                rgb = upright.convert("RGB")
    except (UnidentifiedImageError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ImageRejectedError(f"undecodable: {type(exc).__name__}") from exc
    except (OSError, SyntaxError, ValueError) as exc:
        # Pillow reports truncated and corrupt data with these.
        raise ImageRejectedError(f"undecodable: {type(exc).__name__}") from exc
    # A fresh image from the pixels alone carries no comment, profile or EXIF over from the upload.
    clean = Image.new("RGB", rgb.size)
    clean.paste(rgb)
    return clean


def process_photo(data: bytes, max_bytes: int, max_edge_px: int) -> ProcessedPhoto:
    """Check an upload and re-encode it into the published and screening versions.

    Parameters
    ----------
    data : bytes
        The uploaded file.
    max_bytes : int
        Largest accepted file.
    max_edge_px : int
        Longest accepted edge, in pixels.

    Returns
    -------
    ProcessedPhoto
        The re-encoded versions.

    Raises
    ------
    ImageRejectedError
        If the file is too big, is not a JPEG, cannot be decoded, or is too large in pixels.
    """
    if len(data) > max_bytes:
        raise ImageRejectedError(f"too_big: {len(data)} bytes")
    if not data.startswith(JPEG_SIGNATURE):
        raise ImageRejectedError("not_jpeg: wrong file signature")
    image = _decode(data, max_edge_px)
    processed = ProcessedPhoto(
        full=_encode(image, FULL_MAX_EDGE_PX),
        thumb=_encode(image, THUMB_MAX_EDGE_PX),
        screening=_encode(image, SCREENING_MAX_EDGE_PX),
        width=image.width,
        height=image.height,
    )
    logger.info(
        "image.processed width=%d height=%d full_bytes=%d thumb_bytes=%d",
        image.width,
        image.height,
        len(processed.full),
        len(processed.thumb),
    )
    return processed
