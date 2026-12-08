"""HTTP request and response shapes for API Gateway HTTP API events (payload format 2.0)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field

from holiday_lights.errors import ApiError, ErrorCode

JSON_UTF8 = "application/json; charset=utf-8"
NO_STORE = "no-store"
CORRELATION_HEADER = "x-correlation-id"
ORIGIN_VERIFY_HEADER = "x-origin-verify"
VIEWER_ADDRESS_HEADER = "cloudfront-viewer-address"
CONTENT_TYPE_HEADER = "content-type"


@dataclass(frozen=True)
class Request:
    """The parts of an HTTP API event the routes use. Header names are lower case.

    Parameters
    ----------
    route_key : str
        For example ``"POST /api/displays"``.
    path_params : Mapping of str to str
        Path parameters.
    query : Mapping of str to str
        Query string parameters.
    headers : Mapping of str to str
        Request headers.
    body : str or None
        Raw body.
    is_base64 : bool
        Whether ``body`` is base64-encoded.
    """

    route_key: str
    path_params: Mapping[str, str] = field(default_factory=dict)
    query: Mapping[str, str] = field(default_factory=dict)
    headers: Mapping[str, str] = field(default_factory=dict)
    body: str | None = None
    is_base64: bool = False


@dataclass(frozen=True)
class Response:
    """A JSON response.

    Parameters
    ----------
    status : int
        HTTP status.
    body : Mapping of str to object
        JSON-serialisable body.
    cache_seconds : int, optional
        Public cache lifetime; 0 means ``no-store``.
    """

    status: int
    body: Mapping[str, object]
    cache_seconds: int = 0


def _string_map(value: object) -> dict[str, str]:
    """Return a str-to-str dict from an event field, dropping anything else."""
    if not isinstance(value, dict):
        return {}
    return {str(key): item for key, item in value.items() if isinstance(item, str)}


def parse_event(event: Mapping[str, object]) -> Request:
    """Build a request from an HTTP API payload 2.0 event.

    Parameters
    ----------
    event : Mapping of str to object
        The Lambda event.

    Returns
    -------
    Request
        The request; header names lower-cased.

    Raises
    ------
    ApiError
        ``validation_failed`` if the event has no route key (not an HTTP API event).
    """
    route_key = event.get("routeKey")
    if not isinstance(route_key, str):
        raise ApiError(ErrorCode.VALIDATION_FAILED, "Unrecognised request.")
    headers = {name.lower(): value for name, value in _string_map(event.get("headers")).items()}
    body = event.get("body")
    return Request(
        route_key=route_key,
        path_params=_string_map(event.get("pathParameters")),
        query=_string_map(event.get("queryStringParameters")),
        headers=headers,
        body=body if isinstance(body, str) else None,
        is_base64=event.get("isBase64Encoded") is True,
    )


def error_body(error: ApiError, correlation_id: str) -> dict[str, object]:
    """Return the JSON body for an error response.

    Parameters
    ----------
    error : ApiError
        The error.
    correlation_id : str
        The request's correlation ID.

    Returns
    -------
    dict of str to object
        ``{"error": {"code", "message"}, "correlationId"}``.
    """
    return {"error": {"code": error.code.value, "message": error.message}, "correlationId": correlation_id}


def to_event_response(
    response: Response, correlation_id: str, *, retry_after: int | None = None
) -> dict[str, object]:
    """Serialise a response for API Gateway.

    Parameters
    ----------
    response : Response
        The response.
    correlation_id : str
        Returned in ``X-Correlation-Id``.
    retry_after : int or None, optional
        Seconds for a ``Retry-After`` header.

    Returns
    -------
    dict of str to object
        The Lambda proxy response.
    """
    cache = f"public, max-age={response.cache_seconds}" if response.cache_seconds > 0 else NO_STORE
    headers = {
        "content-type": JSON_UTF8,
        "cache-control": cache,
        CORRELATION_HEADER: correlation_id,
    }
    if retry_after is not None:
        headers["retry-after"] = str(retry_after)
    return {
        "statusCode": response.status,
        "headers": headers,
        "body": json.dumps(response.body, ensure_ascii=False, separators=(",", ":")),
        "isBase64Encoded": False,
    }
