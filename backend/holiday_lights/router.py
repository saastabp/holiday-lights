"""The API request pipeline: correlation ID, entry/exit logs, origin check, routing and error mapping."""

from __future__ import annotations

import hmac
import json
import logging
from collections.abc import Callable, Mapping

from holiday_lights.context import AppContext
from holiday_lights.errors import ApiError, ErrorCode
from holiday_lights.google_geocode import GeocodeUnavailableError
from holiday_lights.obs import Metric, logged_request, resolve_correlation_id
from holiday_lights.routes.displays import add_display, add_note, get_display, list_displays
from holiday_lights.routes.geocode import geocode
from holiday_lights.routes.health import health
from holiday_lights.routes.photos import request_photo_uploads
from holiday_lights.routes.reports import create_report
from holiday_lights.web import (
    CORRELATION_HEADER,
    ORIGIN_VERIFY_HEADER,
    Request,
    Response,
    error_body,
    parse_event,
    to_event_response,
)

logger = logging.getLogger(__name__)

Route = Callable[[AppContext, Request], Response]

ROUTES: Mapping[str, Route] = {
    "GET /api/health": health,
    "GET /api/displays": list_displays,
    "GET /api/displays/{placeId}": get_display,
    "POST /api/geocode": geocode,
    "POST /api/displays": add_display,
    "POST /api/displays/{placeId}/notes": add_note,
    "POST /api/displays/{placeId}/photos": request_photo_uploads,
    "POST /api/reports": create_report,
}
UNKNOWN_ROUTE = "unknown"


def _raw_header(event: Mapping[str, object], name: str) -> str | None:
    """Read a header from the raw event, ignoring case."""
    headers = event.get("headers")
    if not isinstance(headers, dict):
        return None
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == name and isinstance(value, str):
            return value
    return None


def _verify_origin(ctx: AppContext, request: Request) -> None:
    """Refuse requests that did not come through CloudFront (no valid ``X-Origin-Verify``)."""
    supplied = request.headers.get(ORIGIN_VERIFY_HEADER)
    expected = ctx.origin_verify_value()
    if supplied is None or not hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8")):
        reason = "missing" if supplied is None else "mismatch"
        logger.warning("authz.origin decision=denied reason=%s", reason)
        raise ApiError(ErrorCode.FORBIDDEN, "Forbidden.")
    logger.info("authz.origin decision=allowed")


def _error_response(error: ApiError, correlation_id: str) -> dict[str, object]:
    """Log an error response at ERROR with its body and traceback, and return it."""
    body = error_body(error, correlation_id)
    logger.exception(
        "request.error status=%d body=%s correlation_id=%s",
        error.status,
        json.dumps(body, ensure_ascii=False),
        correlation_id,
    )
    return to_event_response(Response(error.status, body), correlation_id, retry_after=error.retry_after)


def _dispatch(ctx: AppContext, event: Mapping[str, object], correlation_id: str) -> dict[str, object]:
    """Run one request through the pipeline and map every failure to an error response."""
    try:
        request = parse_event(event)
        _verify_origin(ctx, request)
        route = ROUTES.get(request.route_key)
        if route is None:
            raise ApiError(ErrorCode.NOT_FOUND, "Unknown route.")
        return to_event_response(route(ctx, request), correlation_id)
    except ApiError as exc:
        if exc.code is ErrorCode.RATE_LIMITED:
            ctx.metrics.count(Metric.RATE_LIMITED)
        return _error_response(exc, correlation_id)
    except GeocodeUnavailableError:
        ctx.metrics.count(Metric.GOOGLE_ERRORS)
        return _error_response(
            ApiError(ErrorCode.UPSTREAM_UNAVAILABLE, "The map service didn't answer. Please try again."),
            correlation_id,
        )
    except Exception:  # noqa: BLE001 -- handler boundary: every failure is logged and becomes a 500
        return _error_response(ApiError(ErrorCode.INTERNAL, "Something went wrong."), correlation_id)


def handle_api_event(ctx: AppContext, event: Mapping[str, object]) -> dict[str, object]:
    """Handle one HTTP API event, with paired entry and exit logs.

    Parameters
    ----------
    ctx : AppContext
        App context.
    event : Mapping of str to object
        API Gateway HTTP API payload 2.0 event.

    Returns
    -------
    dict of str to object
        The Lambda proxy response; never raises.
    """
    correlation_id = resolve_correlation_id(_raw_header(event, CORRELATION_HEADER))
    route_key = event.get("routeKey")
    params = event.get("pathParameters")
    place_id = params.get("placeId") if isinstance(params, dict) else None
    with logged_request(
        logger,
        route_key if isinstance(route_key, str) else UNKNOWN_ROUTE,
        correlation_id,
        place_id=place_id,
    ) as outcome:
        response = _dispatch(ctx, event, correlation_id)
        outcome.status = int(str(response["statusCode"]))
        return response
