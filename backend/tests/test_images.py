"""Server-side re-encoding: metadata (GPS included) removed, sizes, orientation, and what is refused."""

from __future__ import annotations

import pytest

from holiday_lights.images import (
    FULL_MAX_EDGE_PX,
    SCREENING_MAX_EDGE_PX,
    THUMB_MAX_EDGE_PX,
    ImageRejectedError,
    process_photo,
)
from tests.images import COMMENT, EXIF_GPS_IFD, ROTATE_90_CW, jpeg, opened, png

MAX_BYTES = 5 * 1024 * 1024
MAX_EDGE = 2048


def test_gps_exif_and_comment_are_removed():
    upload = jpeg(gps=True)
    # The fixture really does carry them.
    assert opened(upload).getexif().get_ifd(EXIF_GPS_IFD)
    assert COMMENT in upload
    processed = process_photo(upload, MAX_BYTES, MAX_EDGE)
    for version in (processed.full, processed.thumb, processed.screening):
        image = opened(version)
        assert image.format == "JPEG"
        assert not image.getexif()
        assert not {"exif", "comment", "icc_profile"} & set(image.info)
        assert COMMENT not in version
        assert b"Exif" not in version


def test_versions_fit_their_sizes():
    processed = process_photo(jpeg(2048, 1536), MAX_BYTES, MAX_EDGE)
    assert opened(processed.full).size == (FULL_MAX_EDGE_PX, 1200)
    assert opened(processed.screening).size == (SCREENING_MAX_EDGE_PX, 768)
    assert opened(processed.thumb).size == (THUMB_MAX_EDGE_PX, 300)
    # Small photos are not enlarged.
    small = process_photo(jpeg(300, 200), MAX_BYTES, MAX_EDGE)
    assert opened(small.full).size == (300, 200)


def test_orientation_is_applied_before_the_tag_is_dropped():
    processed = process_photo(jpeg(400, 200, orientation=ROTATE_90_CW), MAX_BYTES, MAX_EDGE)
    assert (processed.width, processed.height) == (200, 400)
    assert opened(processed.full).size == (200, 400)


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (png(), "not_jpeg"),
        (b"GIF89a" + bytes(2000), "not_jpeg"),
        (b"\xff\xd8\xff\xe0" + bytes(2000), "undecodable"),
        (jpeg()[:600], "undecodable"),
        (jpeg(2100, 100), "too_large"),
    ],
)
def test_other_files_are_refused(data, reason):
    with pytest.raises(ImageRejectedError, match=reason):
        process_photo(data, MAX_BYTES, MAX_EDGE)


def test_oversize_file_is_refused_before_decoding():
    with pytest.raises(ImageRejectedError, match="too_big"):
        process_photo(jpeg(), 1000, MAX_EDGE)
