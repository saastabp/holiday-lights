"""``POST /api/reports``: store a visitor's report and email the owner."""

from __future__ import annotations

import logging
from http import HTTPStatus
from urllib.parse import urlencode

from botocore.exceptions import BotoCoreError, ClientError

from holiday_lights.context import AppContext
from holiday_lights.rate_limit import RateAction
from holiday_lights.store import Report, iso_utc, new_item_id
from holiday_lights.validation import ReportTargetType, parse_report_request, read_json_body
from holiday_lights.web import Request, Response

logger = logging.getLogger(__name__)

# Opens the reported place in Google Maps for the owner.
MAPS_SEARCH_URL = "https://www.google.com/maps/search/"


def _place_link(place_id: str) -> str:
    """Return a Google Maps link to a place ID (Maps URLs ``search`` action)."""
    return f"{MAPS_SEARCH_URL}?{urlencode({'api': '1', 'query': 'place', 'query_place_id': place_id})}"


def _alert_text(stage: str, report: Report) -> str:
    """Return the plain-text email body for a report."""
    # Displays and notes can be hidden; a photo is taken down by deleting it (PLAN 7.4).
    action = "Delete" if report.target_type == ReportTargetType.PHOTO else "Hide"
    command = action.lower()
    lines = [
        f"Stage: {stage}",
        f"Season: {report.season}",
        f"Report ID: {report.report_id}",
        f"Received: {iso_utc(report.created_at)}",
        f"Reason: {report.reason}",
        f"Target: {report.target_type} {report.target_id or ''}".rstrip(),
        f"Place ID: {report.place_id}",
        f"Place: {_place_link(report.place_id)}",
        f"Details: {report.details or '(none)'}",
        "",
        f"{action} it with: scripts/moderate --stage "
        f"{stage} --season {report.season} {command} {report.target_type} {report.place_id} "
        f"{report.target_id or ''}".rstrip(),
    ]
    return "\n".join(lines)


def create_report(ctx: AppContext, request: Request) -> Response:
    """Store a report and send the owner an email; the report is kept even if the email fails.

    Parameters
    ----------
    ctx : AppContext
        App context.
    request : Request
        Body ``{placeId, target: {type, id?}, reason, details?}``.

    Returns
    -------
    Response
        202 ``{received: true}``.

    Raises
    ------
    ApiError
        ``validation_failed`` or ``rate_limited``.
    """
    shared = ctx.config.shared
    client = ctx.client_hash(request)
    ctx.rate_limiter.check(client, RateAction.REPORTS)
    body = parse_report_request(
        read_json_body(request, shared.limits.request_body_max_bytes), shared.limits, shared.report_reasons
    )
    now = ctx.clock()
    report = Report(
        report_id=new_item_id(now),
        season=ctx.season_of(now),
        place_id=body.place_id,
        target_type=body.target_type.value,
        target_id=body.target_id,
        reason=body.reason,
        details=body.details,
        created_at=now,
        client_hash=client,
    )
    ctx.store.put_report(report)
    stage = ctx.config.stage
    try:
        ctx.alerts.publish(f"Holiday Lights ({stage}) report: {report.reason}", _alert_text(stage, report))
    except (BotoCoreError, ClientError):
        logger.exception("sns.publish_failed report_id=%s", report.report_id)
    return Response(HTTPStatus.ACCEPTED, {"received": True})
