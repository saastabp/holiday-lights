"""Request bodies and parameters: parsing, schema checks and text normalisation."""

from __future__ import annotations

import base64
import binascii
import json
import math
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from holiday_lights.config import Limits
from holiday_lights.errors import ApiError, ErrorCode
from holiday_lights.web import CONTENT_TYPE_HEADER, Request

# Google place IDs are URL-safe base64-like strings.
PLACE_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{10,512}$")
BYTES_PER_KB = 1024
BYTES_PER_MB = BYTES_PER_KB * BYTES_PER_KB
# IDs this app generates (note IDs, photo IDs).
ITEM_ID_PATTERN = re.compile(r"^[A-Za-z0-9-]{8,64}$")
SEASON_PATTERN = re.compile(r"^\d{4}$")
JSON_CONTENT_TYPE = "application/json"
_WHITESPACE = re.compile(r"\s+")
# Unicode categories removed from user text: control, surrogate, private use, unassigned.
_DROPPED_CATEGORIES = frozenset({"Cc", "Cs", "Co", "Cn"})
# Format characters are dropped too (bidi overrides can disguise text), except the zero-width joiner
# that emoji sequences need.
_FORMAT_CATEGORY = "Cf"
_ZERO_WIDTH_JOINER = "\N{ZERO WIDTH JOINER}"


class ReportTargetType(StrEnum):
    """What a report points at."""

    DISPLAY = "display"
    NOTE = "note"
    PHOTO = "photo"


@dataclass(frozen=True)
class GeocodeRequest:
    """``POST /api/geocode``: exactly one of a place ID, an address or a location.

    Parameters
    ----------
    place_id : str or None
        A Google place ID.
    address : str or None
        Typed address text.
    lat, lng : float or None
        A location from the browser.
    """

    place_id: str | None = None
    address: str | None = None
    lat: float | None = None
    lng: float | None = None


@dataclass(frozen=True)
class AddDisplayRequest:
    """``POST /api/displays``.

    Parameters
    ----------
    place_id : str
        Google place ID of the display.
    note : str or None
        Optional first note.
    """

    place_id: str
    note: str | None


@dataclass(frozen=True)
class AddNoteRequest:
    """``POST /api/displays/{placeId}/notes``.

    Parameters
    ----------
    text : str
        The note.
    """

    text: str


@dataclass(frozen=True)
class PhotoUploadRequest:
    """``POST /api/displays/{placeId}/photos``.

    Parameters
    ----------
    sizes : tuple of int
        Size in bytes of each file the browser will upload (an early check; S3 enforces the real limit).
    """

    sizes: tuple[int, ...]


@dataclass(frozen=True)
class ReportRequest:
    """``POST /api/reports``.

    Parameters
    ----------
    place_id : str
        The display the report is about.
    target_type : ReportTargetType
        The display itself, one of its notes or one of its photos.
    target_id : str or None
        Note or photo ID; None for the display.
    reason : str
        One of the configured report reasons.
    details : str or None
        Optional free text.
    """

    place_id: str
    target_type: ReportTargetType
    target_id: str | None
    reason: str
    details: str | None


def _invalid(message: str) -> ApiError:
    """Return a validation error with a visitor-safe message."""
    return ApiError(ErrorCode.VALIDATION_FAILED, message)


def normalize_text(value: str) -> str:
    r"""Normalise user text: NFC, drop control and format characters, collapse whitespace, trim.

    Parameters
    ----------
    value : str
        Raw text from a request.

    Returns
    -------
    str
        The cleaned text, possibly empty.

    Examples
    --------
    >>> normalize_text("  Big\n\ttree\N{RIGHT-TO-LEFT OVERRIDE}  ")
    'Big tree'
    """
    kept = []
    for char in unicodedata.normalize("NFC", value):
        category = unicodedata.category(char)
        if category in _DROPPED_CATEGORIES:
            if char.isspace():
                kept.append(" ")
            continue
        if category == _FORMAT_CATEGORY and char != _ZERO_WIDTH_JOINER:
            continue
        kept.append(char)
    return _WHITESPACE.sub(" ", "".join(kept)).strip()


def parse_json_body(
    body: str | None, *, is_base64: bool, content_type: str | None, max_bytes: int
) -> dict[str, object]:
    """Decode a JSON object request body, enforcing the size limit and content type.

    Parameters
    ----------
    body : str or None
        The raw body from the API Gateway event.
    is_base64 : bool
        Whether API Gateway base64-encoded the body.
    content_type : str or None
        The ``Content-Type`` header.
    max_bytes : int
        Largest accepted body in bytes.

    Returns
    -------
    dict of str to object
        The parsed object.

    Raises
    ------
    ApiError
        ``validation_failed`` if the body is missing, too large, not JSON or not an object.
    """
    if content_type is None or content_type.split(";")[0].strip().lower() != JSON_CONTENT_TYPE:
        raise _invalid("Send the request as application/json.")
    if not body:
        raise _invalid("The request body is empty.")
    try:
        raw = base64.b64decode(body, validate=True) if is_base64 else body.encode("utf-8")
    except (binascii.Error, ValueError) as exc:
        raise _invalid("The request body could not be read.") from exc
    if len(raw) > max_bytes:
        raise _invalid("The request body is too large.")
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise _invalid("The request body is not valid JSON.") from exc
    if not isinstance(data, dict):
        raise _invalid("The request body must be a JSON object.")
    return data


def read_json_body(request: Request, max_bytes: int) -> dict[str, object]:
    """Decode a request's JSON object body (see ``parse_json_body``).

    Parameters
    ----------
    request : Request
        The request.
    max_bytes : int
        Largest accepted body in bytes.

    Returns
    -------
    dict of str to object
        The parsed object.

    Raises
    ------
    ApiError
        ``validation_failed`` if the body is missing, too large, not JSON or not an object.
    """
    return parse_json_body(
        request.body,
        is_base64=request.is_base64,
        content_type=request.headers.get(CONTENT_TYPE_HEADER),
        max_bytes=max_bytes,
    )


def _check_fields(body: Mapping[str, object], allowed: frozenset[str]) -> None:
    """Reject fields the route does not accept."""
    unknown = sorted(set(body) - allowed)
    if unknown:
        raise _invalid(f"Unknown field: {unknown[0]}.")


def parse_place_id(value: object) -> str:
    """Check a place ID from a path parameter or body field.

    Parameters
    ----------
    value : object
        The candidate value.

    Returns
    -------
    str
        The place ID.

    Raises
    ------
    ApiError
        ``validation_failed`` if it is not a well-formed place ID.
    """
    if not isinstance(value, str) or not PLACE_ID_PATTERN.fullmatch(value):
        raise _invalid("The place ID is not valid.")
    return value


def _text(
    body: Mapping[str, object], key: str, max_chars: int, *, required: bool, label: str
) -> str | None:
    """Return a normalised text field, None when optional and empty, or raise on bad input."""
    value = body.get(key)
    if value is None:
        if required:
            raise _invalid(f"{label} is required.")
        return None
    if not isinstance(value, str):
        raise _invalid(f"{label} must be text.")
    text = normalize_text(value)
    if not text:
        if required:
            raise _invalid(f"{label} is required.")
        return None
    if len(text) > max_chars:
        raise _invalid(f"{label} must be at most {max_chars} characters.")
    return text


def _coordinate(body: Mapping[str, object], key: str) -> float:
    """Return a finite numeric coordinate, or raise."""
    value = body.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise _invalid(f"'{key}' must be a number.")
    return float(value)


def parse_geocode_request(body: Mapping[str, object], limits: Limits) -> GeocodeRequest:
    """Validate a geocode request body.

    Parameters
    ----------
    body : Mapping of str to object
        Parsed JSON body.
    limits : Limits
        Shared limits.

    Returns
    -------
    GeocodeRequest
        Exactly one lookup mode filled in.

    Raises
    ------
    ApiError
        ``validation_failed`` for unknown fields, a mix of modes, or bad values.
    """
    _check_fields(body, frozenset({"placeId", "address", "lat", "lng"}))
    modes = [("placeId" in body), ("address" in body), ("lat" in body or "lng" in body)]
    if sum(modes) != 1:
        raise _invalid("Send exactly one of placeId, address, or lat and lng.")
    if "placeId" in body:
        return GeocodeRequest(place_id=parse_place_id(body["placeId"]))
    if "address" in body:
        address = _text(body, "address", limits.address_max_chars, required=True, label="The address")
        return GeocodeRequest(address=address)
    return GeocodeRequest(lat=_coordinate(body, "lat"), lng=_coordinate(body, "lng"))


def parse_add_display_request(body: Mapping[str, object], limits: Limits) -> AddDisplayRequest:
    """Validate an add-display request body.

    Parameters
    ----------
    body : Mapping of str to object
        Parsed JSON body.
    limits : Limits
        Shared limits.

    Returns
    -------
    AddDisplayRequest
        The request.

    Raises
    ------
    ApiError
        ``validation_failed`` for unknown fields or bad values.
    """
    _check_fields(body, frozenset({"placeId", "note"}))
    return AddDisplayRequest(
        place_id=parse_place_id(body.get("placeId")),
        note=_text(body, "note", limits.note_max_chars, required=False, label="The note"),
    )


def parse_add_note_request(body: Mapping[str, object], limits: Limits) -> AddNoteRequest:
    """Validate an add-note request body.

    Parameters
    ----------
    body : Mapping of str to object
        Parsed JSON body.
    limits : Limits
        Shared limits.

    Returns
    -------
    AddNoteRequest
        The request.

    Raises
    ------
    ApiError
        ``validation_failed`` for unknown fields or an empty or long note.
    """
    _check_fields(body, frozenset({"text"}))
    text = _text(body, "text", limits.note_max_chars, required=True, label="The note")
    if text is None:
        raise _invalid("The note is required.")
    return AddNoteRequest(text=text)


def _photo_size(entry: object, limits: Limits) -> int:
    """Check one ``files`` entry and return its size."""
    if not isinstance(entry, dict):
        raise _invalid("Each file must be an object.")
    _check_fields(entry, frozenset({"contentType", "size"}))
    if entry.get("contentType") != limits.photo_content_type:
        raise _invalid(f"Photos must be uploaded as {limits.photo_content_type}.")
    size = entry.get("size")
    if not isinstance(size, int) or isinstance(size, bool):
        raise _invalid("Each file needs its size in bytes.")
    if not limits.photo_min_bytes <= size <= limits.photo_max_bytes:
        raise _invalid(
            f"A photo must be {limits.photo_min_bytes // BYTES_PER_KB} KB to "
            f"{limits.photo_max_bytes // BYTES_PER_MB} MB."
        )
    return size


def parse_photo_upload_request(body: Mapping[str, object], limits: Limits) -> PhotoUploadRequest:
    """Validate a request for photo upload targets.

    Parameters
    ----------
    body : Mapping of str to object
        Parsed JSON body ``{files: [{contentType, size}]}``.
    limits : Limits
        Shared limits.

    Returns
    -------
    PhotoUploadRequest
        The request.

    Raises
    ------
    ApiError
        ``validation_failed`` for unknown fields, no files, too many, or a wrong type or size.
    """
    _check_fields(body, frozenset({"files"}))
    files = body.get("files")
    if not isinstance(files, list) or not files:
        raise _invalid("List the photos to upload.")
    if len(files) > limits.photos_per_request:
        raise _invalid(f"Upload at most {limits.photos_per_request} photos at a time.")
    return PhotoUploadRequest(sizes=tuple(_photo_size(entry, limits) for entry in files))


def parse_report_request(
    body: Mapping[str, object], limits: Limits, reasons: tuple[str, ...]
) -> ReportRequest:
    """Validate a report request body.

    Parameters
    ----------
    body : Mapping of str to object
        Parsed JSON body.
    limits : Limits
        Shared limits.
    reasons : tuple of str
        Allowed reasons.

    Returns
    -------
    ReportRequest
        The request.

    Raises
    ------
    ApiError
        ``validation_failed`` for unknown fields, an unknown reason or target, or bad values.
    """
    _check_fields(body, frozenset({"placeId", "target", "reason", "details"}))
    target = body.get("target")
    if not isinstance(target, dict):
        raise _invalid("'target' must be an object.")
    _check_fields(target, frozenset({"type", "id"}))
    try:
        target_type = ReportTargetType(str(target.get("type")))
    except ValueError as exc:
        raise _invalid("'target.type' must be display, note or photo.") from exc
    target_id = target.get("id")
    if target_type is ReportTargetType.DISPLAY:
        if target_id is not None:
            raise _invalid("'target.id' is not used for a display.")
    elif not isinstance(target_id, str) or not ITEM_ID_PATTERN.fullmatch(target_id):
        raise _invalid("'target.id' is not valid.")
    reason = body.get("reason")
    if not isinstance(reason, str) or reason not in reasons:
        raise _invalid("'reason' is not one of the allowed reasons.")
    return ReportRequest(
        place_id=parse_place_id(body.get("placeId")),
        target_type=target_type,
        target_id=target_id if isinstance(target_id, str) else None,
        reason=reason,
        details=_text(
            body, "details", limits.report_details_max_chars, required=False, label="The details"
        ),
    )


def parse_season(value: str | None, *, current: int, first: int) -> int:
    """Return the season from a ``year`` query parameter, defaulting to the current one.

    Parameters
    ----------
    value : str or None
        The parameter value.
    current : int
        The current season.
    first : int
        The earliest season that exists.

    Returns
    -------
    int
        The season year.

    Raises
    ------
    ApiError
        ``validation_failed`` if it is not a four-digit year from ``first`` to ``current``.
    """
    if value is None:
        return current
    if not SEASON_PATTERN.fullmatch(value):
        raise _invalid("'year' must be a four-digit year.")
    season = int(value)
    if not first <= season <= current:
        raise _invalid(f"'year' must be from {first} to {current}.")
    return season
