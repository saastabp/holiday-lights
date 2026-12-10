"""Display routes: list a season, show one display, add a display, add a note."""

from __future__ import annotations

import logging
from http import HTTPStatus

from holiday_lights.context import AppContext
from holiday_lights.errors import ApiError, ErrorCode
from holiday_lights.obs import Metric
from holiday_lights.rate_limit import RateAction
from holiday_lights.routes.geocode import resolve_place
from holiday_lights.routes.note_gate import new_note, note_saved, screen_note
from holiday_lights.routes.shapes import display_json, note_json, photo_json
from holiday_lights.store import (
    AddNoteOutcome,
    Coordinates,
    Display,
    DisplayEntry,
    Note,
    Visibility,
)
from holiday_lights.validation import (
    parse_add_display_request,
    parse_add_note_request,
    parse_place_id,
    parse_season,
    read_json_body,
)
from holiday_lights.web import Request, Response

logger = logging.getLogger(__name__)

# CloudFront honours this (up to its policy's max TTL), so a burst of visitors costs one Lambda call.
LIST_CACHE_SECONDS = 30


def _not_found() -> ApiError:
    """Return the error for a missing or hidden display."""
    return ApiError(ErrorCode.NOT_FOUND, "That display isn't on the map.")


def _notes_full() -> ApiError:
    """Return the error for a display at its note limit."""
    return ApiError(ErrorCode.LIMIT_REACHED, "This display already has as many notes as it can hold.")


def list_displays(ctx: AppContext, request: Request) -> Response:
    """List the visible displays of a season.

    Parameters
    ----------
    ctx : AppContext
        App context.
    request : Request
        Optional ``year`` query parameter.

    Returns
    -------
    Response
        200 ``{season, displays: [{placeId, lat, lng, noteCount, photoCount, summary?}]}``, cacheable.

    Raises
    ------
    ApiError
        ``validation_failed`` for a bad ``year``.
    """
    shared = ctx.config.shared
    season = parse_season(
        request.query.get("year"), current=ctx.current_season(), first=shared.season.first_season
    )
    displays = [
        display_json(entry, shared.limits.summary_max_chars)
        for entry in ctx.store.season_entries(season)
        if entry.display.map_coords() is not None
    ]
    logger.info("displays.list season=%d count=%d", season, len(displays))
    return Response(
        HTTPStatus.OK, {"season": season, "displays": displays}, cache_seconds=LIST_CACHE_SECONDS
    )


def get_display(ctx: AppContext, request: Request) -> Response:
    """Return one display with its visible notes and approved photos.

    Parameters
    ----------
    ctx : AppContext
        App context.
    request : Request
        Path parameter ``placeId``; optional ``year``.

    Returns
    -------
    Response
        200 ``{placeId, lat, lng, notes: [{id, text, createdAt}], photos: [{id, url, thumbUrl, caption?}]}``.

    Raises
    ------
    ApiError
        ``validation_failed`` or ``not_found``.
    """
    place_id = parse_place_id(request.path_params.get("placeId"))
    season = parse_season(
        request.query.get("year"),
        current=ctx.current_season(),
        first=ctx.config.shared.season.first_season,
    )
    entry = ctx.store.display_entry(season, place_id)
    coords = entry.display.map_coords() if entry is not None else None
    if entry is None or coords is None:
        raise _not_found()
    return Response(
        HTTPStatus.OK,
        {
            "placeId": entry.display.place_id,
            "lat": coords.lat,
            "lng": coords.lng,
            "notes": [note_json(note) for note in entry.visible_notes()],
            "photos": [photo_json(photo) for photo in entry.approved_photos()],
        },
    )


def _held(note: Note | None) -> bool:
    """Return whether a saved note was held for the owner."""
    return note is not None and note.status is Visibility.HIDDEN


def add_display(ctx: AppContext, request: Request) -> Response:
    """Add a display to the current season, or add the note to it if it is already there.

    The server looks the place ID up itself; coordinates from the browser are never used. A note is
    screened first (PLAN §7.5), so a rejected one costs no Google lookup and saves nothing.

    Parameters
    ----------
    ctx : AppContext
        App context.
    request : Request
        Body ``{placeId, note?}``.

    Returns
    -------
    Response
        201 ``{display, created: true, noteHeld}`` or 200 ``{display, created: false, noteAdded, noteHeld}``;
        ``noteHeld`` is true when the note was saved but held for the owner.

    Raises
    ------
    ApiError
        ``validation_failed``, ``rate_limited``, ``note_rejected``, ``no_match``, ``outside_area``,
        ``forbidden`` (the place was removed by the owner) or ``limit_reached``.
    holiday_lights.google_geocode.GeocodeUnavailableError
        If Google cannot answer.
    """
    limits = ctx.config.shared.limits
    client = ctx.client_hash(request)
    ctx.rate_limiter.check(client, RateAction.DISPLAYS)
    body = parse_add_display_request(read_json_body(request, limits.request_body_max_bytes), limits)
    screening = screen_note(ctx, body.note) if body.note is not None else None
    place = resolve_place(ctx, body.place_id)
    now = ctx.clock()
    season = ctx.season_of(now)
    note = None
    if body.note is not None and screening is not None:
        note = new_note(place.place_id, body.note, client, now, screening)
    display = Display(
        place_id=place.place_id,
        coords=Coordinates(place.lat, place.lng, now),
        status=Visibility.VISIBLE,
        note_count=1 if note else 0,
        photo_count=0,
        created_at=now,
        client_hash=client,
    )
    if ctx.store.create_display(season, display, note):
        ctx.metrics.count(Metric.DISPLAYS_CREATED)
        if note is not None and screening is not None:
            note_saved(ctx, season, note, screening)
        entry = DisplayEntry(display, (note,) if note else ())
        return Response(
            HTTPStatus.CREATED,
            {
                "display": display_json(entry, limits.summary_max_chars),
                "created": True,
                "noteHeld": _held(note),
            },
        )

    # Already on the map: read it with its notes, so the reply carries the real count and summary.
    existing = ctx.store.display_entry(season, place.place_id)
    if existing is None:
        raise RuntimeError(f"display {place.place_id} existed a moment ago but is gone")
    if existing.display.map_coords() is None:
        logger.info("displays.add_refused place_id=%s reason=hidden", place.place_id)
        raise ApiError(ErrorCode.FORBIDDEN, "This place can't be added to the map.")
    note_added = False
    if note is not None and screening is not None:
        outcome = ctx.store.add_note(season, note, limits.notes_per_display)
        if outcome is AddNoteOutcome.LIMIT_REACHED:
            raise _notes_full()
        if outcome is not AddNoteOutcome.ADDED:
            raise RuntimeError(f"note on existing display {place.place_id} refused: {outcome}")
        note_saved(ctx, season, note, screening)
        note_added = True
        existing = DisplayEntry(existing.display, (*existing.notes, note))
    return Response(
        HTTPStatus.OK,
        {
            "display": display_json(existing, limits.summary_max_chars),
            "created": False,
            "noteAdded": note_added,
            "noteHeld": note_added and _held(note),
        },
    )


def add_note(ctx: AppContext, request: Request) -> Response:
    """Add a note to a display in the current season, once it has been screened (PLAN §7.5).

    Parameters
    ----------
    ctx : AppContext
        App context.
    request : Request
        Path parameter ``placeId``; body ``{text}``.

    Returns
    -------
    Response
        201 ``{note: {id, text, createdAt}}`` when published, or 202 ``{held: true}`` when held for the
        owner.

    Raises
    ------
    ApiError
        ``validation_failed``, ``rate_limited``, ``note_rejected``, ``not_found`` or ``limit_reached``.
    """
    limits = ctx.config.shared.limits
    place_id = parse_place_id(request.path_params.get("placeId"))
    client = ctx.client_hash(request)
    ctx.rate_limiter.check(client, RateAction.NOTES)
    body = parse_add_note_request(read_json_body(request, limits.request_body_max_bytes), limits)
    screening = screen_note(ctx, body.text)
    now = ctx.clock()
    season = ctx.season_of(now)
    note = new_note(place_id, body.text, client, now, screening)
    outcome = ctx.store.add_note(season, note, limits.notes_per_display)
    if outcome is AddNoteOutcome.LIMIT_REACHED:
        raise _notes_full()
    if outcome is not AddNoteOutcome.ADDED:
        raise _not_found()
    note_saved(ctx, season, note, screening)
    if _held(note):
        return Response(HTTPStatus.ACCEPTED, {"held": True})
    return Response(HTTPStatus.CREATED, {"note": note_json(note)})
