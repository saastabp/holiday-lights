"""The dashboard's "Recent new displays" widget (PLAN §11): a CloudWatch custom widget that returns HTML.

CloudWatch calls the ``dashboard-widget`` Lambda with the dashboard's time range, using the viewer's own
credentials, and shows the HTML it returns. Each display added in the range gets links to its DynamoDB
rows, to its place on the map and to its photos. The HTML holds only IDs, states, times and links, never a
note or a caption, and every value in it is escaped.
"""

from __future__ import annotations

import html
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from holiday_lights.config import DashboardConfig
from holiday_lights.context import DashboardContext
from holiday_lights.media import REVIEW_LINK_SECONDS, photo_keys, public_path
from holiday_lights.obs import MS_PER_SECOND, logged_request, resolve_correlation_id
from holiday_lights.season import season_for
from holiday_lights.store import DisplayEntry, Photo, PhotoStatus, display_sk, note_sk, photo_sk, season_pk

logger = logging.getLogger(__name__)

OPERATION = "dashboard.recent_displays"
# The newest displays shown; the summary line says how many more the time range holds.
MAX_ROWS = 50
# A display's notes get one link each up to this many, then a count of the rest.
MAX_NOTE_LINKS = 10
TIME_FORMAT = "%Y-%m-%d %H:%M"
SECONDS_PER_MINUTE = 60
# Longest dashboard name or widget ID written to the entry log.
CONTEXT_FIELD_MAX_CHARS = 128
# The DynamoDB console's item editor. AWS doesn't document this fragment; it is what the console links to
# itself, so it may change.
DYNAMODB_CONSOLE_URL = "https://{region}.console.aws.amazon.com/dynamodbv2/home"
DYNAMODB_ITEM_VIEW = "edit-item"
DYNAMODB_ITEM_MODE = "2"
DYNAMODB_ITEM_ROUTE = "ROUTE_ITEM_EXPLORER"
# The site's query parameters for a selected display and a past season (frontend/js/links.js pageUrlFor);
# tests/test_dashboard.py checks they still match.
MAP_PLACE_PARAM = "d"
MAP_SEASON_PARAM = "year"
HEADINGS = ("Added (Hawaiʻi)", "Display", "Status", "Notes", "Photos")
LINK_SEPARATOR = " · "
# What CloudWatch shows when it asks the function to describe itself.
DESCRIPTION = (
    "Recent new displays: each display added in the dashboard's time range, newest first, with links to "
    "its DynamoDB rows, to it on the map and to its photos. Takes no parameters."
)
BAD_REQUEST_HTML = "<p>This widget could not read the dashboard's time range.</p>"
NO_DISPLAYS_HTML = "<p>No new displays in this time range.</p>"


class WidgetEventError(ValueError):
    """The event is not a custom-widget request with a time range."""


@dataclass(frozen=True)
class TimeRange:
    """The dashboard's time range.

    Parameters
    ----------
    start, end : datetime
        Bounds in UTC; ``start`` is included and ``end`` is not.
    """

    start: datetime
    end: datetime


def _epoch_ms(source: Mapping[str, object], key: str) -> datetime:
    """Read one bound in epoch milliseconds, or raise WidgetEventError."""
    value = source.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise WidgetEventError(f"timeRange.{key} must be epoch milliseconds")
    return datetime.fromtimestamp(value / MS_PER_SECOND, UTC)


def parse_time_range(event: Mapping[str, object]) -> TimeRange:
    """Return the time range of a custom-widget request; a zoomed-in range wins over the dashboard's.

    Parameters
    ----------
    event : Mapping of str to object
        The request CloudWatch sends (``widgetContext.timeRange``, in epoch milliseconds).

    Returns
    -------
    TimeRange
        The range to show.

    Raises
    ------
    WidgetEventError
        If the event has no usable time range.

    Examples
    --------
    >>> parse_time_range({"widgetContext": {"timeRange": {"start": 0, "end": 60000}}}).end.minute
    1
    """
    widget = event.get("widgetContext")
    if not isinstance(widget, dict):
        raise WidgetEventError("the event has no widgetContext")
    time_range = widget.get("timeRange")
    if not isinstance(time_range, dict):
        raise WidgetEventError("the widgetContext has no timeRange")
    zoom = time_range.get("zoom")
    source = zoom if isinstance(zoom, dict) and "start" in zoom else time_range
    start, end = _epoch_ms(source, "start"), _epoch_ms(source, "end")
    if start >= end:
        raise WidgetEventError("the time range is empty")
    return TimeRange(start, end)


def dynamodb_item_url(region: str, table: str, pk: str, sk: str) -> str:
    """Return a link that opens one item in the DynamoDB console.

    Parameters
    ----------
    region : str
        The table's region.
    table : str
        Table name.
    pk, sk : str
        The item's key.

    Returns
    -------
    str
        The console link.

    Examples
    --------
    >>> dynamodb_item_url("us-west-2", "t", "SEASON#2026", "DISPLAY#ChIJ1")
    'https://us-west-2.console.aws.amazon.com/dynamodbv2/home?region=us-west-2#edit-item?itemMode=2&pk=SEASON%232026&route=ROUTE_ITEM_EXPLORER&sk=DISPLAY%23ChIJ1&table=t'
    """
    console = f"{DYNAMODB_CONSOLE_URL.format(region=region)}?{urlencode({'region': region})}"
    item = urlencode(
        {"itemMode": DYNAMODB_ITEM_MODE, "pk": pk, "route": DYNAMODB_ITEM_ROUTE, "sk": sk, "table": table}
    )
    return f"{console}#{DYNAMODB_ITEM_VIEW}?{item}"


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


def photo_url(ctx: DashboardContext, season: int, photo: Photo) -> str | None:
    """Return where a photo can be seen: its public URL once approved, a temporary link while in review.

    Parameters
    ----------
    ctx : DashboardContext
        The widget's context.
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
        return f"{ctx.config.site_url}{public_path(photo.full_key)}"
    if photo.status is PhotoStatus.REVIEW:
        review_key = photo_keys(season, photo.place_id, photo.photo_id).review
        return ctx.media.presigned_get(review_key, REVIEW_LINK_SECONDS)
    return None


def _link(url: str, text: str) -> str:
    """Return an escaped link that opens in a new tab."""
    return f'<a href="{html.escape(url)}" target="_blank" rel="noopener noreferrer">{html.escape(text)}</a>'


def _item_link(config: DashboardConfig, season: int, sort_key: str, text: str) -> str:
    """Return a link to one of the season's items in the DynamoDB console."""
    return _link(dynamodb_item_url(config.region, config.table_name, season_pk(season), sort_key), text)


def _cells(ctx: DashboardContext, season: int, current_season: int, entry: DisplayEntry) -> tuple[str, ...]:
    """Return one display's table cells, as HTML."""
    config = ctx.config
    display = entry.display
    added = display.created_at.astimezone(ZoneInfo(config.shared.season.timezone)).strftime(TIME_FORMAT)
    display_links = [_item_link(config, season, display_sk(display.place_id), "row")]
    if display.map_coords() is not None:
        display_links.append(_link(map_url(config.site_url, display.place_id, season, current_season), "map"))
    notes = [
        _item_link(config, season, note_sk(note.place_id, note.note_id), str(number))
        for number, note in enumerate(entry.notes[:MAX_NOTE_LINKS], start=1)
    ]
    if len(entry.notes) > MAX_NOTE_LINKS:
        notes.append(html.escape(f"+{len(entry.notes) - MAX_NOTE_LINKS} more"))
    photos = []
    for photo in entry.photos:
        links = [_item_link(config, season, photo_sk(photo.place_id, photo.photo_id), "row")]
        url = photo_url(ctx, season, photo)
        if url is not None:
            links.append(_link(url, "photo"))
        photos.append(f"{html.escape(photo.status)} {LINK_SEPARATOR.join(links)}")
    return (
        html.escape(added),
        f"{html.escape(display.place_id)}<br>{LINK_SEPARATOR.join(display_links)}",
        html.escape(display.status),
        " ".join(notes) or "0",
        "<br>".join(photos) or "none",
    )


def render_recent_displays(ctx: DashboardContext, time_range: TimeRange) -> str:
    """Return the widget's HTML: the displays added in the time range, newest first, with their links.

    Parameters
    ----------
    ctx : DashboardContext
        The widget's context.
    time_range : TimeRange
        The dashboard's time range.

    Returns
    -------
    str
        An HTML fragment: a summary line and a table, or a line saying there is nothing to show.
    """
    rule = ctx.config.shared.season
    first = max(rule.first_season, season_for(time_range.start, rule.timezone, rule.start_month))
    last = season_for(time_range.end, rule.timezone, rule.start_month)
    current = season_for(ctx.clock(), rule.timezone, rule.start_month)
    found = [
        (season, entry)
        for season in range(first, last + 1)
        for entry in ctx.store.season_entries(season)
        if time_range.start <= entry.display.created_at < time_range.end
    ]
    found.sort(key=lambda pair: pair[1].display.created_at, reverse=True)
    shown = found[:MAX_ROWS]
    logger.info("dashboard.query seasons=%d-%d found=%d shown=%d", first, last, len(found), len(shown))
    if not shown:
        return NO_DISPLAYS_HTML
    if len(found) == len(shown):
        count = f"{len(found)} new {'display' if len(found) == 1 else 'displays'}"
    else:
        count = f"The newest {len(shown)} of {len(found)} new displays"
    minutes = REVIEW_LINK_SECONDS // SECONDS_PER_MINUTE
    summary = html.escape(
        f"{count} in this time range, newest first. Links to photos in review work for {minutes} minutes."
    )
    header = "".join(f"<th>{html.escape(heading)}</th>" for heading in HEADINGS)
    rows = "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in _cells(ctx, season, current, entry)) + "</tr>"
        for season, entry in shown
    )
    return f"<p>{summary}</p><table><thead><tr>{header}</tr></thead><tbody>{rows}</tbody></table>"


def _context_fields(event: Mapping[str, object]) -> dict[str, object]:
    """Return the dashboard name and widget ID for the entry log, when CloudWatch sent usable ones."""
    widget = event.get("widgetContext")
    if not isinstance(widget, dict):
        return {}
    fields: dict[str, object] = {}
    for key, name in (("dashboardName", "dashboard"), ("widgetId", "widget")):
        value = widget.get(key)
        if isinstance(value, str) and len(value) <= CONTEXT_FIELD_MAX_CHARS:
            fields[name] = value
    return fields


def handle_widget(ctx: DashboardContext, event: Mapping[str, object]) -> str:
    """Answer one custom-widget request from CloudWatch.

    Parameters
    ----------
    ctx : DashboardContext
        The widget's context.
    event : Mapping of str to object
        The request: ``{"describe": true}``, or one with ``widgetContext``.

    Returns
    -------
    str
        The widget's HTML, a short error line if the request has no usable time range, or the description
        when CloudWatch asks for it.

    Raises
    ------
    Exception
        Anything unexpected, after it is logged; CloudWatch shows the error in the widget.
    """
    if event.get("describe") is True:
        return DESCRIPTION
    correlation_id = resolve_correlation_id(None)
    with logged_request(logger, OPERATION, correlation_id, **_context_fields(event)) as outcome:
        try:
            time_range = parse_time_range(event)
        except WidgetEventError:
            logger.exception(
                "dashboard.bad_event correlation_id=%s response=%s", correlation_id, BAD_REQUEST_HTML
            )
            outcome.status = "bad_request"
            return BAD_REQUEST_HTML
        try:
            page = render_recent_displays(ctx, time_range)
        except Exception:
            logger.exception("dashboard.failed correlation_id=%s", correlation_id)
            outcome.status = "failed"
            raise
        outcome.status = "ok"
        return page
