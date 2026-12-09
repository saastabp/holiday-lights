"""Site links: reading map and photo links copied from the site, and building them."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest

from holiday_lights.media import MediaBucket, parse_public_path, photo_keys
from holiday_lights.site_links import SiteLinkError, SiteTarget, map_url, parse_site_link, photo_view_url
from holiday_lights.store import Photo, PhotoStatus
from tests.conftest import PLACE_ID

SITE = "https://kauaiholidaylights.com"
DEV_SITE = "https://d111111abcdef8.cloudfront.net"
PHOTO_ID = "9f1c2c1e-8a39-4c1e-9a58-2f2b7d6b1e0a"
NOW = datetime(2026, 12, 10, tzinfo=UTC)
CLIENT = "0123456789abcdef0123456789abcdef"


@pytest.mark.parametrize(
    ("link", "expected"),
    [
        (f"{SITE}/?d={PLACE_ID}", SiteTarget(PLACE_ID, None)),
        (f"{SITE}?d={PLACE_ID}", SiteTarget(PLACE_ID, None)),
        (f"{SITE}/index.html?d={PLACE_ID}&year=2026", SiteTarget(PLACE_ID, 2026)),
        (f"  https://www.KauaiHolidayLights.com/?year=2026&d={PLACE_ID}#x \n", SiteTarget(PLACE_ID, 2026)),
        (f"{SITE}/photos/2026/{PLACE_ID}/{PHOTO_ID}.jpg", SiteTarget(PLACE_ID, 2026, PHOTO_ID)),
        (f"{SITE}/photos/2026/{PLACE_ID}/{PHOTO_ID}-thumb.jpg?v=1", SiteTarget(PLACE_ID, 2026, PHOTO_ID)),
    ],
)
def test_map_and_photo_links_are_read(link: str, expected: SiteTarget):
    assert parse_site_link(link, SITE) == expected


@pytest.mark.parametrize(
    "link",
    [
        f"{DEV_SITE}/?d={PLACE_ID}",  # the other stage: the same place can be on both
        f"http://kauaiholidaylights.com/?d={PLACE_ID}",
        f"https://kauaiholidaylights.com:8443/?d={PLACE_ID}",
        f"https://kauaiholidaylights.com.example.net/?d={PLACE_ID}",
        f"https://user@kauaiholidaylights.com/?d={PLACE_ID}",
        f"https://evil.example/?next=kauaiholidaylights.com&d={PLACE_ID}",
        f"kauaiholidaylights.com/?d={PLACE_ID}",
    ],
)
def test_links_to_any_other_site_are_refused(link: str):
    with pytest.raises(SiteLinkError, match="is not a link to"):
        parse_site_link(link, SITE)


@pytest.mark.parametrize(
    "path",
    [
        "/",
        f"/?d={PLACE_ID}&d=ChIJotherPlace0001",
        "/?d=not%20a%20place",
        f"/?d={PLACE_ID}&year=26",
        f"/?d={PLACE_ID}&year=2026&year=2027",
        f"/about?d={PLACE_ID}",
        f"/photos/2026/{PLACE_ID}/not-a-uuid.jpg",
        f"/photos/2026/{PLACE_ID}/{PHOTO_ID}.png",
        f"/photos/2026/{PLACE_ID}/{PHOTO_ID.upper()}.jpg",
        f"/photos/26/{PLACE_ID}/{PHOTO_ID}.jpg",
        f"/photos/2026/{PLACE_ID}/extra/{PHOTO_ID}.jpg",
        f"/review/2026/{PLACE_ID}/{PHOTO_ID}.jpg",
        f"/uploads/2026/{PLACE_ID}/{PHOTO_ID}.jpg",
    ],
)
def test_links_of_other_shapes_are_refused(path: str):
    with pytest.raises(SiteLinkError, match="neither a link to a display"):
        parse_site_link(f"{SITE}{path}", SITE)


def test_a_malformed_link_is_refused():
    with pytest.raises(SiteLinkError, match="is not a link"):
        parse_site_link("https://[kauaiholidaylights.com/?d=x", SITE)


def test_public_photo_paths_need_the_leading_slash_and_the_photos_prefix():
    assert parse_public_path(f"/photos/2026/{PLACE_ID}/{PHOTO_ID}.jpg") is not None
    assert parse_public_path(f"photos/2026/{PLACE_ID}/{PHOTO_ID}.jpg") is None
    assert parse_public_path(f"//photos/2026/{PLACE_ID}/{PHOTO_ID}.jpg") is None


def test_built_links_read_back_to_what_they_name(media: MediaBucket):
    assert parse_site_link(map_url(SITE, PLACE_ID, 2026, 2027), SITE) == SiteTarget(PLACE_ID, 2026)
    assert parse_site_link(map_url(SITE, PLACE_ID, 2026, 2026), SITE) == SiteTarget(PLACE_ID, None)
    photo_id = str(uuid.uuid4())
    keys = photo_keys(2026, PLACE_ID, photo_id)
    approved = Photo(photo_id, PLACE_ID, PhotoStatus.APPROVED, keys.full, keys.thumb, NOW, CLIENT)
    view = photo_view_url(SITE, media, 2026, approved)
    assert view is not None
    assert parse_site_link(view, SITE) == SiteTarget(PLACE_ID, 2026, photo_id)


@pytest.mark.parametrize("status", [PhotoStatus.PENDING, PhotoStatus.REJECTED])
def test_a_photo_without_a_file_has_no_view_link(media: MediaBucket, status: PhotoStatus):
    keys = photo_keys(2026, PLACE_ID, PHOTO_ID)
    photo = Photo(PHOTO_ID, PLACE_ID, status, keys.full, keys.thumb, NOW, CLIENT)
    assert photo_view_url(SITE, media, 2026, photo) is None
