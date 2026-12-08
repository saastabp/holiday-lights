"""``POST /api/geocode``: resolve a place ID, typed address or location to candidates. Nothing is stored."""

from __future__ import annotations

import logging
from http import HTTPStatus

from holiday_lights.context import AppContext
from holiday_lights.errors import ApiError, ErrorCode
from holiday_lights.geo import distance_m
from holiday_lights.google_geocode import GeocodeResult
from holiday_lights.rate_limit import RateAction
from holiday_lights.routes.shapes import display_json
from holiday_lights.store import Coordinates, DisplayEntry
from holiday_lights.validation import parse_geocode_request, read_json_body
from holiday_lights.web import Request, Response

logger = logging.getLogger(__name__)


def _outside_area(ctx: AppContext) -> ApiError:
    """Return the error for a location outside the region."""
    return ApiError(ErrorCode.OUTSIDE_AREA, f"That location isn't on {ctx.config.shared.region.name}.")


def _no_match() -> ApiError:
    """Return the error for a lookup with no results."""
    return ApiError(ErrorCode.NO_MATCH, "We couldn't find that address. Check it and try again.")


def _inside_region(ctx: AppContext, results: list[GeocodeResult]) -> list[GeocodeResult]:
    """Keep results inside the region, dropping repeated place IDs, best first."""
    bounds = ctx.config.shared.region.bounds
    seen: set[str] = set()
    kept: list[GeocodeResult] = []
    for result in results:
        if result.place_id in seen or not bounds.contains(result.lat, result.lng):
            continue
        seen.add(result.place_id)
        kept.append(result)
    return kept


def resolve_place(ctx: AppContext, place_id: str) -> GeocodeResult:
    """Look up a place ID on the server and check it is inside the region.

    Parameters
    ----------
    ctx : AppContext
        App context.
    place_id : str
        Place ID from the browser.

    Returns
    -------
    GeocodeResult
        Google's result; use its ``place_id``, which may differ from the one sent.

    Raises
    ------
    ApiError
        ``no_match`` if Google does not know the ID; ``outside_area`` if it is outside the region.
    holiday_lights.google_geocode.GeocodeUnavailableError
        If Google cannot answer.
    """
    results = ctx.geocoder.by_place_id(place_id)
    if not results:
        raise _no_match()
    inside = _inside_region(ctx, results)
    if not inside:
        raise _outside_area(ctx)
    return inside[0]


def _on_map(ctx: AppContext) -> list[tuple[DisplayEntry, Coordinates]]:
    """Return the current season's displays that are on the map, with their coordinates."""
    shown: list[tuple[DisplayEntry, Coordinates]] = []
    for entry in ctx.store.season_entries(ctx.current_season()):
        coords = entry.display.map_coords()
        if coords is not None:
            shown.append((entry, coords))
    return shown


def _nearby(
    ctx: AppContext, candidate: GeocodeResult, shown: list[tuple[DisplayEntry, Coordinates]]
) -> list[dict[str, object]]:
    """Return the other displays on the map close enough to be the candidate's lights, nearest first."""
    limits = ctx.config.shared.limits
    close: list[tuple[float, DisplayEntry]] = []
    for entry, coords in shown:
        if entry.display.place_id == candidate.place_id:
            continue
        distance = distance_m(candidate.lat, candidate.lng, coords.lat, coords.lng)
        if distance <= limits.nearby_duplicate_meters:
            close.append((distance, entry))
    close.sort(key=lambda pair: pair[0])
    return [
        {**display_json(entry, limits.summary_max_chars), "distanceM": round(distance)}
        for distance, entry in close
    ]


def _candidate(result: GeocodeResult, nearby: list[dict[str, object]]) -> dict[str, object]:
    """Return the JSON form of a candidate."""
    return {
        "placeId": result.place_id,
        "address": result.address,
        "lat": result.lat,
        "lng": result.lng,
        "partialMatch": result.partial_match,
        "nearby": nearby,
    }


def geocode(ctx: AppContext, request: Request) -> Response:
    """Return candidate places for a place ID, an address or a location.

    Parameters
    ----------
    ctx : AppContext
        App context.
    request : Request
        Body: one of ``{placeId}``, ``{address}``, ``{lat, lng}``.

    Returns
    -------
    Response
        200 ``{candidates: [{placeId, address, lat, lng, partialMatch, nearby}]}``. ``nearby`` lists the
        other displays on the map within the duplicate distance of that candidate, nearest first, in the
        list form plus ``distanceM`` (PLAN §5.3).

    Raises
    ------
    ApiError
        ``validation_failed``, ``rate_limited``, ``outside_area`` or ``no_match``.
    holiday_lights.google_geocode.GeocodeUnavailableError
        If Google cannot answer.
    """
    limits = ctx.config.shared.limits
    ctx.rate_limiter.check(ctx.client_hash(request), RateAction.GEOCODE)
    lookup = parse_geocode_request(read_json_body(request, limits.request_body_max_bytes), limits)
    if lookup.lat is not None and lookup.lng is not None:
        mode = "location"
        if not ctx.config.shared.region.bounds.contains(lookup.lat, lookup.lng):
            logger.info("geocode.outside_area mode=%s google_called=false", mode)
            raise _outside_area(ctx)
        results = ctx.geocoder.by_location(lookup.lat, lookup.lng)
    elif lookup.place_id is not None:
        mode = "place_id"
        results = ctx.geocoder.by_place_id(lookup.place_id)
    else:
        mode = "address"
        results = ctx.geocoder.by_address(lookup.address or "")
    if not results:
        raise _no_match()
    candidates = _inside_region(ctx, results)[: limits.geocode_max_candidates]
    if not candidates:
        logger.info("geocode.outside_area mode=%s google_called=true results=%d", mode, len(results))
        raise _outside_area(ctx)
    shown = _on_map(ctx)
    nearby = [_nearby(ctx, candidate, shown) for candidate in candidates]
    logger.info(
        "geocode.result mode=%s candidates=%d nearby=%d", mode, len(candidates), sum(len(n) for n in nearby)
    )
    return Response(
        HTTPStatus.OK,
        {"candidates": [_candidate(c, n) for c, n in zip(candidates, nearby, strict=True)]},
    )
