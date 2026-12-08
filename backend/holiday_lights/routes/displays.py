"""Display routes: list a season, show one display, add a display, add a note."""

from __future__ import annotations

import logging
from http import HTTPStatus

from holiday_lights.context import AppContext
from holiday_lights.errors import ApiError, ErrorCode
from holiday_lights.rate_limit import RateAction
from holiday_lights.routes.geocode import resolve_place
from holiday_lights.store import AddNoteOutcome, Display, DisplayEntry, Note, Visibility, iso_utc, new_item_id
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
ELLIPSIS = "…"


def summarize(text: str, max_chars: int) -> str:
    """Shorten text to at most ``max_chars`` characters, at a word boundary where possible.

    Parameters
    ----------
    text : str
        Normalised note text.
    max_chars : int
        Longest result, ellipsis included.

    Returns
    -------
    str
        The text, or its start followed by an ellipsis.

    Examples
    --------
    >>> summarize("Huge reindeer on the roof and a lit palm", 20)
    'Huge reindeer on…'
    """
    if len(text) <= max_chars:
        return text
    cut = text[: max_chars - len(ELLIPSIS)]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip() + ELLIPSIS


def _display_json(entry: DisplayEntry, summary_max_chars: int) -> dict[str, object]:
    """Return the list form of a display: location, counts and a short summary."""
    notes = entry.visible_notes()
    body: dict[str, object] = {
        "placeId": entry.display.place_id,
        "lat": entry.display.lat,
        "lng": entry.display.lng,
        "noteCount": len(notes),
        "photoCount": entry.display.photo_count,
    }
    if notes:
        body["summary"] = summarize(notes[0].text, summary_max_chars)
    return body


def _note_json(note: Note) -> dict[str, object]:
    """Return the JSON form of a note."""
    return {"id": note.note_id, "text": note.text, "createdAt": iso_utc(note.created_at)}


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
        _display_json(entry, shared.limits.summary_max_chars)
        for entry in ctx.store.season_entries(season)
        if entry.display.status is Visibility.VISIBLE
    ]
    logger.info("displays.list season=%d count=%d", season, len(displays))
    return Response(
        HTTPStatus.OK, {"season": season, "displays": displays}, cache_seconds=LIST_CACHE_SECONDS
    )


def get_display(ctx: AppContext, request: Request) -> Response:
    """Return one display with its visible notes.

    Parameters
    ----------
    ctx : AppContext
        App context.
    request : Request
        Path parameter ``placeId``; optional ``year``.

    Returns
    -------
    Response
        200 ``{placeId, lat, lng, notes: [{id, text, createdAt}], photos: []}``.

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
    if entry is None or entry.display.status is Visibility.HIDDEN:
        raise _not_found()
    return Response(
        HTTPStatus.OK,
        {
            "placeId": entry.display.place_id,
            "lat": entry.display.lat,
            "lng": entry.display.lng,
            "notes": [_note_json(note) for note in entry.visible_notes()],
            "photos": [],
        },
    )


def add_display(ctx: AppContext, request: Request) -> Response:
    """Add a display to the current season, or add the note to it if it is already there.

    The server looks the place ID up itself; coordinates from the browser are never used.

    Parameters
    ----------
    ctx : AppContext
        App context.
    request : Request
        Body ``{placeId, note?}``.

    Returns
    -------
    Response
        201 ``{display, created: true}`` or 200 ``{display, created: false, noteAdded}``.

    Raises
    ------
    ApiError
        ``validation_failed``, ``rate_limited``, ``no_match``, ``outside_area``, ``forbidden`` (the place
        was removed by the owner) or ``limit_reached``.
    holiday_lights.google_geocode.GeocodeUnavailableError
        If Google cannot answer.
    """
    limits = ctx.config.shared.limits
    client = ctx.client_hash(request)
    ctx.rate_limiter.check(client, RateAction.DISPLAYS)
    body = parse_add_display_request(read_json_body(request, limits.request_body_max_bytes), limits)
    place = resolve_place(ctx, body.place_id)
    now = ctx.clock()
    season = ctx.season_of(now)
    note = None
    if body.note is not None:
        note = Note(new_item_id(now), place.place_id, body.note, Visibility.VISIBLE, now, client)
    display = Display(
        place_id=place.place_id,
        lat=place.lat,
        lng=place.lng,
        geocoded_at=now,
        status=Visibility.VISIBLE,
        note_count=1 if note else 0,
        photo_count=0,
        created_at=now,
        client_hash=client,
    )
    if ctx.store.create_display(season, display, note):
        entry = DisplayEntry(display, (note,) if note else ())
        return Response(
            HTTPStatus.CREATED, {"display": _display_json(entry, limits.summary_max_chars), "created": True}
        )

    # Already on the map: read it with its notes, so the reply carries the real count and summary.
    existing = ctx.store.display_entry(season, place.place_id)
    if existing is None:
        raise RuntimeError(f"display {place.place_id} existed a moment ago but is gone")
    if existing.display.status is Visibility.HIDDEN:
        logger.info("displays.add_refused place_id=%s reason=hidden", place.place_id)
        raise ApiError(ErrorCode.FORBIDDEN, "This place can't be added to the map.")
    note_added = False
    if note is not None:
        outcome = ctx.store.add_note(season, note, limits.notes_per_display)
        if outcome is AddNoteOutcome.LIMIT_REACHED:
            raise _notes_full()
        if outcome is not AddNoteOutcome.ADDED:
            raise RuntimeError(f"note on existing display {place.place_id} refused: {outcome}")
        note_added = True
        existing = DisplayEntry(existing.display, (*existing.notes, note))
    return Response(
        HTTPStatus.OK,
        {
            "display": _display_json(existing, limits.summary_max_chars),
            "created": False,
            "noteAdded": note_added,
        },
    )


def add_note(ctx: AppContext, request: Request) -> Response:
    """Add a note to a display in the current season.

    Parameters
    ----------
    ctx : AppContext
        App context.
    request : Request
        Path parameter ``placeId``; body ``{text}``.

    Returns
    -------
    Response
        201 ``{note: {id, text, createdAt}}``.

    Raises
    ------
    ApiError
        ``validation_failed``, ``rate_limited``, ``not_found`` or ``limit_reached``.
    """
    limits = ctx.config.shared.limits
    place_id = parse_place_id(request.path_params.get("placeId"))
    client = ctx.client_hash(request)
    ctx.rate_limiter.check(client, RateAction.NOTES)
    body = parse_add_note_request(read_json_body(request, limits.request_body_max_bytes), limits)
    now = ctx.clock()
    note = Note(new_item_id(now), place_id, body.text, Visibility.VISIBLE, now, client)
    outcome = ctx.store.add_note(ctx.season_of(now), note, limits.notes_per_display)
    if outcome is AddNoteOutcome.LIMIT_REACHED:
        raise _notes_full()
    if outcome is not AddNoteOutcome.ADDED:
        raise _not_found()
    logger.info("notes.added place_id=%s note_id=%s length=%d", place_id, note.note_id, len(note.text))
    return Response(HTTPStatus.CREATED, {"note": _note_json(note)})
