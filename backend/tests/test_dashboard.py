"""The dashboard's custom widget against moto: which displays it lists, the links it builds, and escaping."""

from __future__ import annotations

import logging
import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from holiday_lights.config import ConfigError, DashboardConfig, load_dashboard_config
from holiday_lights.context import DashboardContext
from holiday_lights.dashboard import (
    BAD_REQUEST_HTML,
    DESCRIPTION,
    MAX_NOTE_LINKS,
    MAX_ROWS,
    NO_DISPLAYS_HTML,
    WidgetEventError,
    handle_widget,
    parse_time_range,
)
from holiday_lights.media import MediaBucket, photo_keys
from holiday_lights.obs import MS_PER_SECOND
from holiday_lights.site_links import MAP_PLACE_PARAM, MAP_SEASON_PARAM
from holiday_lights.store import (
    Coordinates,
    Display,
    Note,
    Photo,
    PhotoStatus,
    Store,
    Visibility,
    new_item_id,
)
from tests.conftest import MEDIA_BUCKET, OTHER_PLACE_ID, PLACE_ID, REGION, REPO_ROOT, TABLE, Clock

SEASON = 2026
SITE = "https://site.example"
CLIENT = "0123456789abcdef0123456789abcdef"
NOTE_TEXT = "<script>alert('note')</script>"
CAPTION = "A caption that must not appear"


@pytest.fixture
def wctx(store: Store, media: MediaBucket, clock: Clock, shared) -> DashboardContext:
    config = DashboardConfig(
        stage="test", region=REGION, table_name=TABLE, media_bucket=MEDIA_BUCKET, site_url=SITE, shared=shared
    )
    return DashboardContext(config=config, store=store, media=media, clock=clock)


def event(start: datetime, end: datetime, **time_range: object) -> dict[str, object]:
    bounds = {"start": int(start.timestamp() * MS_PER_SECOND), "end": int(end.timestamp() * MS_PER_SECOND)}
    return {
        "widgetContext": {
            "dashboardName": "holiday-lights-test",
            "widgetId": "widget-1",
            "timeRange": {**bounds, **time_range},
        }
    }


def add_display(
    store: Store, created: datetime, place_id: str = PLACE_ID, status: Visibility = Visibility.VISIBLE
) -> None:
    coords = Coordinates(22.07, -159.32, created)
    note = Note(new_item_id(created), place_id, NOTE_TEXT, Visibility.VISIBLE, created, CLIENT)
    assert store.create_display(SEASON, Display(place_id, coords, status, 1, 0, created, CLIENT), note)


def add_photo(store: Store, created: datetime, status: PhotoStatus) -> Photo:
    photo_id = str(uuid.uuid4())
    keys = photo_keys(SEASON, PLACE_ID, photo_id)
    photo = Photo(photo_id, PLACE_ID, PhotoStatus.PENDING, keys.full, keys.thumb, created, CLIENT)
    store.add_pending_photos(SEASON, PLACE_ID, [photo], 12, created)
    if status is PhotoStatus.APPROVED:
        store.approve_photo(
            SEASON, photo, from_status=PhotoStatus.PENDING, caption=CAPTION, screening=None, max_photos=12
        )
    elif status is not PhotoStatus.PENDING:
        store.close_photo(
            SEASON,
            photo,
            from_status=PhotoStatus.PENDING,
            to_status=status,
            caption=CAPTION,
            screening=None,
            expires_at=None,
        )
    return photo


def hrefs(page: str) -> list[str]:
    return re.findall(r'href="([^"]+)"', page)


def test_describe_returns_the_description(wctx):
    assert handle_widget(wctx, {"describe": True}) == DESCRIPTION


def test_lists_only_displays_added_in_the_range_newest_first(wctx, store, clock):
    add_display(store, clock.now - timedelta(days=20), OTHER_PLACE_ID)
    add_display(store, clock.now - timedelta(days=1))
    page = handle_widget(wctx, event(clock.now - timedelta(days=14), clock.now))
    assert PLACE_ID in page
    assert OTHER_PLACE_ID not in page
    assert "1 new display in this time range" in page
    wide = handle_widget(wctx, event(clock.now - timedelta(days=30), clock.now))
    assert wide.index(PLACE_ID) < wide.index(OTHER_PLACE_ID)


def test_nothing_in_the_range_says_so(wctx, clock):
    assert handle_widget(wctx, event(clock.now - timedelta(days=1), clock.now)) == NO_DISPLAYS_HTML


def test_rows_link_to_the_dynamodb_items_and_the_map(wctx, store, clock):
    add_display(store, clock.now - timedelta(hours=1))
    links = hrefs(handle_widget(wctx, event(clock.now - timedelta(days=1), clock.now)))
    display_link, map_link, note_link = links
    assert display_link.startswith(f"https://{REGION}.console.aws.amazon.com/dynamodbv2/home?region={REGION}#")
    # Escaped for the attribute; the key's "#" is encoded in the link itself.
    assert f"pk=SEASON%23{SEASON}&amp;" in display_link
    assert f"sk=DISPLAY%23{PLACE_ID}&amp;" in display_link
    assert f"table={TABLE}" in display_link
    assert map_link == f"{SITE}/?{MAP_PLACE_PARAM}={PLACE_ID}"
    assert f"sk=DISPLAY%23{PLACE_ID}%23NOTE%23" in note_link


def test_a_hidden_display_has_no_map_link_and_a_past_season_names_its_year(wctx, store, clock):
    add_display(store, clock.now - timedelta(hours=1), OTHER_PLACE_ID, Visibility.HIDDEN)
    add_display(store, clock.now - timedelta(hours=2))
    clock.now = datetime(2027, 8, 1, tzinfo=UTC)  # the 2027 season has begun
    links = hrefs(handle_widget(wctx, event(datetime(2026, 12, 9, tzinfo=UTC), clock.now)))
    map_links = [link for link in links if link.startswith(SITE)]
    assert map_links == [f"{SITE}/?{MAP_PLACE_PARAM}={PLACE_ID}&amp;{MAP_SEASON_PARAM}={SEASON}"]


def test_photo_links_follow_the_photo_state(wctx, store, clock, caplog):
    caplog.set_level(logging.INFO)
    created = clock.now - timedelta(hours=1)
    add_display(store, created)
    approved = add_photo(store, created, PhotoStatus.APPROVED)
    review = add_photo(store, created, PhotoStatus.REVIEW)
    add_photo(store, created, PhotoStatus.REJECTED)
    add_photo(store, created, PhotoStatus.PENDING)
    page = handle_widget(wctx, event(clock.now - timedelta(days=1), clock.now))
    photo_links = [link for link in hrefs(page) if "console.aws.amazon.com" not in link]
    review_key = photo_keys(SEASON, PLACE_ID, review.photo_id).review
    public = f"{SITE}/photos/{SEASON}/{PLACE_ID}/{approved.photo_id}.jpg"
    # The map link, the approved photo's public URL and a temporary link to the review copy; the rejected
    # and pending photos have no file to show.
    assert len(photo_links) == 3
    assert public in photo_links
    assert any(review_key in link and "X-Amz-Signature" in link for link in photo_links)
    # The signing is logged by key; the link, which grants access, never is.
    assert f"s3.presign_get key={review_key} " in caplog.text
    assert "X-Amz-Signature" not in caplog.text
    # One DynamoDB link per photo, display and note.
    assert sum("console.aws.amazon.com" in link for link in hrefs(page)) == 6


def test_user_text_and_captions_never_reach_the_html(wctx, store, clock):
    created = clock.now - timedelta(hours=1)
    add_display(store, created)
    add_photo(store, created, PhotoStatus.APPROVED)
    page = handle_widget(wctx, event(clock.now - timedelta(days=1), clock.now))
    assert "<script>" not in page
    assert "alert" not in page
    assert CAPTION not in page


def test_many_notes_get_a_capped_number_of_links(wctx, store, clock, shared):
    created = clock.now - timedelta(hours=1)
    add_display(store, created)
    for _ in range(MAX_NOTE_LINKS + 2):
        note = Note(new_item_id(created), PLACE_ID, "more", Visibility.VISIBLE, created, CLIENT)
        store.add_note(SEASON, note, shared.limits.notes_per_display)
    page = handle_widget(wctx, event(clock.now - timedelta(days=1), clock.now))
    assert sum("NOTE%23" in link for link in hrefs(page)) == MAX_NOTE_LINKS
    assert "+3 more" in page


def test_a_wide_range_shows_the_newest_rows_and_says_how_many_there_were(wctx, store, clock):
    for index in range(MAX_ROWS + 2):
        add_display(store, clock.now - timedelta(minutes=index + 1), f"ChIJtestPlaceId{index:04d}")
    page = handle_widget(wctx, event(clock.now - timedelta(days=1), clock.now))
    assert f"The newest {MAX_ROWS} of {MAX_ROWS + 2}" in page
    assert "ChIJtestPlaceId0000" in page
    assert f"ChIJtestPlaceId{MAX_ROWS + 1:04d}" not in page


def test_a_zoomed_range_wins():
    zoomed = {"start": 60_000, "end": 120_000}
    request = event(datetime(2026, 12, 1, tzinfo=UTC), datetime(2026, 12, 9, tzinfo=UTC), zoom=zoomed)
    parsed = parse_time_range(request)
    assert (parsed.start.minute, parsed.end.minute) == (1, 2)


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"widgetContext": "x"},
        {"widgetContext": {}},
        {"widgetContext": {"timeRange": {"start": 0}}},
        {"widgetContext": {"timeRange": {"start": True, "end": 5}}},
        {"widgetContext": {"timeRange": {"start": -1, "end": 5}}},
        {"widgetContext": {"timeRange": {"start": 5, "end": 5}}},
    ],
)
def test_requests_without_a_usable_range_are_refused(bad):
    with pytest.raises(WidgetEventError):
        parse_time_range(bad)


def test_a_bad_request_is_logged_with_its_response(wctx, caplog):
    caplog.set_level(logging.INFO)
    assert handle_widget(wctx, {"widgetContext": {}}) == BAD_REQUEST_HTML
    errors = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert errors
    assert errors[0].exc_info
    assert BAD_REQUEST_HTML in errors[0].getMessage()
    assert "status=bad_request" in caplog.text


def test_entry_and_exit_logs_pair(wctx, clock, caplog):
    caplog.set_level(logging.INFO)
    handle_widget(wctx, event(clock.now - timedelta(days=1), clock.now))
    start = [r.getMessage() for r in caplog.records if r.getMessage().startswith("request.start")]
    end = [r.getMessage() for r in caplog.records if r.getMessage().startswith("request.end")]
    assert len(start) == len(end) == 1
    assert "dashboard=holiday-lights-test widget=widget-1" in start[0]
    correlation = re.search(r"correlation_id=(\S+)", start[0])
    assert correlation is not None
    assert correlation.group(1) in end[0]
    assert re.search(r"status=ok duration_ms=\d+", end[0])


def test_map_link_parameters_match_the_sites_share_links():
    links_js = (REPO_ROOT / "frontend" / "js" / "links.js").read_text(encoding="utf-8")
    assert f"url.searchParams.set('{MAP_PLACE_PARAM}', placeId)" in links_js
    assert f"url.searchParams.set('{MAP_SEASON_PARAM}', String(season))" in links_js


@pytest.mark.parametrize(
    "site_url", ["http://site.example", "https://site.example/", "https://", "site.example"]
)
def test_the_site_url_must_be_an_https_origin(site_url):
    environ = {
        "STAGE": "test",
        "AWS_REGION": REGION,
        "TABLE_NAME": TABLE,
        "MEDIA_BUCKET": MEDIA_BUCKET,
        "SITE_URL": site_url,
    }
    with pytest.raises(ConfigError, match="SITE_URL"):
        load_dashboard_config(environ)
    environ["SITE_URL"] = SITE
    assert load_dashboard_config(environ).site_url == SITE
