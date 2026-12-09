"""The site's own links (PLAN §5.4, §7.4): to a display on the map and to photos, built and read.

The dashboard widget and the owner CLI build them. The CLI also reads the map and photo links the owner
copies from the site, so a note or photo seen there can be dealt with without looking up its IDs.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import parse_qs, urlencode, urlsplit

from holiday_lights.media import REVIEW_LINK_SECONDS, MediaBucket, parse_public_path, photo_keys, public_path
from holiday_lights.store import Photo, PhotoStatus
from holiday_lights.validation import PLACE_ID_PATTERN, SEASON_PATTERN

# The site's query parameters for a selected display and a past season (frontend/js/links.js pageUrlFor);
# tests/test_dashboard.py checks they still match.
MAP_PLACE_PARAM = "d"
MAP_SEASON_PARAM = "year"
HTTPS_SCHEME = "https"
# Prod also answers on www. (redirecting to the apex), so a link copied there is still the same site.
WWW_PREFIX = "www."
# The paths a map link can have: the page itself.
MAP_PATHS = frozenset({"", "/", "/index.html"})


class SiteLinkError(ValueError):
    """A link is not one of this site's map or photo links."""


@dataclass(frozen=True)
class SiteTarget:
    """What a link copied from the site points at.

    Parameters
    ----------
    place_id : str
        The display's place ID.
    season : int or None
        The season the link names; None for a map link without ``year``, which shows the current season.
    photo_id : str or None, optional
        The photo, for a photo link; None for a map link.
    """

    place_id: str
    season: int | None
    photo_id: str | None = None


def map_url(site_url: str, place_id: str, season: int, current_season: int) -> str:
    """Return the site's link to a display, as the site's own share link builds it.

    Parameters
    ----------
    site_url : str
        The site's origin.
    place_id : str
        The display's place ID.
    season : int
        The display's season.
    current_season : int
        The season the site shows by default; any other is named in the link.

    Returns
    -------
    str
        The link.

    Examples
    --------
    >>> map_url("https://example.com", "ChIJ1", 2026, 2027)
    'https://example.com/?d=ChIJ1&year=2026'
    """
    query = {MAP_PLACE_PARAM: place_id}
    if season != current_season:
        query[MAP_SEASON_PARAM] = str(season)
    return f"{site_url}/?{urlencode(query)}"


def photo_view_url(site_url: str, media: MediaBucket, season: int, photo: Photo) -> str | None:
    """Return where the owner can see a photo: its public link once approved, a temporary one in review.

    Parameters
    ----------
    site_url : str
        The site's origin.
    media : MediaBucket
        The media bucket, which signs the temporary link to a review copy.
    season : int
        The photo's season.
    photo : Photo
        The photo item.

    Returns
    -------
    str or None
        The link, or None for a pending or rejected photo, which has no file to show.
    """
    if photo.status is PhotoStatus.APPROVED:
        return f"{site_url}{public_path(photo.full_key)}"
    if photo.status is PhotoStatus.REVIEW:
        review_key = photo_keys(season, photo.place_id, photo.photo_id).review
        return media.presigned_get(review_key, REVIEW_LINK_SECONDS)
    return None


def _map_target(query: str) -> SiteTarget | None:
    """Read a map link's query: exactly one valid place ID and at most one season; None otherwise."""
    params = parse_qs(query)
    places = params.get(MAP_PLACE_PARAM, [])
    seasons = params.get(MAP_SEASON_PARAM, [])
    if len(places) != 1 or len(seasons) > 1 or PLACE_ID_PATTERN.fullmatch(places[0]) is None:
        return None
    if not seasons:
        return SiteTarget(places[0], None)
    # The same "year" parameter the API reads, so the same four-digit rule.
    if SEASON_PATTERN.fullmatch(seasons[0]) is None:
        return None
    return SiteTarget(places[0], int(seasons[0]))


def parse_site_link(link: str, site_url: str) -> SiteTarget:
    """Read a map or photo link copied from the site.

    Parameters
    ----------
    link : str
        A map link (``https://<site>/?d=<placeId>``, with ``&year=<season>`` for a past season) or a photo
        link (``https://<site>/photos/<season>/<placeId>/<photoId>.jpg``, or its ``-thumb.jpg``).
    site_url : str
        The stage's site origin. A link to any other site is refused: the same place can be on both
        stages, so a dev link must never act on prod.

    Returns
    -------
    SiteTarget
        The display the link points at, and for a photo link the photo.

    Raises
    ------
    SiteLinkError
        If the link is for another site, or is neither a map link nor a photo link.

    Examples
    --------
    >>> parse_site_link("https://example.com/?d=ChIJabc123456&year=2026", "https://example.com")
    SiteTarget(place_id='ChIJabc123456', season=2026, photo_id=None)
    """
    site = urlsplit(site_url).netloc.lower()
    try:
        parts = urlsplit(link.strip())
    except ValueError as exc:
        raise SiteLinkError(f"{link} is not a link") from exc
    same_site = bool(site) and parts.netloc.lower() in {site, f"{WWW_PREFIX}{site}"}
    if parts.scheme != HTTPS_SCHEME or not same_site:
        raise SiteLinkError(f"{link} is not a link to {site_url}")
    photo = parse_public_path(parts.path)
    if photo is not None:
        return SiteTarget(photo.place_id, photo.season, photo.photo_id)
    target = _map_target(parts.query) if parts.path in MAP_PATHS else None
    if target is None:
        map_shape = f"…/?{MAP_PLACE_PARAM}=<placeId>"
        raise SiteLinkError(f"{link} is neither a link to a display on the map ({map_shape}) nor to a photo")
    return target
