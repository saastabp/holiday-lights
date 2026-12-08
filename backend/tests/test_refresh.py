"""The geocode-refresh job against moto: what each Google answer does, the stops, the cap and the alarms."""

from __future__ import annotations

import dataclasses
import logging
from datetime import UTC, datetime, timedelta

import boto3
import pytest
from botocore.exceptions import ClientError

from holiday_lights.alerts import Alerts
from holiday_lights.config import RefreshConfig, SharedSettings
from holiday_lights.context import RefreshContext
from holiday_lights.google_geocode import (
    GeocodeResult,
    GeocodeUnavailableError,
    PlaceLookupError,
    PlaceRetiredError,
)
from holiday_lights.obs import Metrics
from holiday_lights.refresh import (
    DEFERRED_ALARM_AGE_DAYS,
    MAX_CONSECUTIVE_OUTAGES,
    RefreshFailedError,
    handle_refresh,
    run_refresh,
)
from holiday_lights.store import Coordinates, Display, Store, Visibility
from tests.conftest import (
    METRICS_NAMESPACE,
    OTHER_PLACE_ID,
    PLACE_ID,
    REGION,
    TABLE,
    Clock,
    metric_counts,
    oahu_result,
)

NOW = datetime(2026, 12, 30, 14, 0, tzinfo=UTC)
STALE = NOW - timedelta(days=26)
FRESH = NOW - timedelta(days=10)
MAX_AGE_DAYS = 25
PLENTY_OF_TIME = 300.0


def plenty_of_time() -> float:
    return PLENTY_OF_TIME


def _config(topic_arn: str, shared: SharedSettings, max_lookups: int = 300) -> RefreshConfig:
    return RefreshConfig(
        stage="test",
        table_name=TABLE,
        google_secret_id="unused",
        alert_topic_arn=topic_arn,
        metrics_namespace=METRICS_NAMESPACE,
        max_coord_age_days=MAX_AGE_DAYS,
        max_lookups_per_run=max_lookups,
        shared=shared,
    )


@pytest.fixture
def refresh_ctx(store, geocoder, topic_arn, shared, metric_lines) -> RefreshContext:
    return RefreshContext(
        config=_config(topic_arn, shared),
        store=store,
        refresher=geocoder,
        alerts=Alerts(boto3.client("sns", region_name=REGION), topic_arn),
        metrics=Metrics(METRICS_NAMESPACE, "test", write=metric_lines.append),
        clock=Clock(NOW),
    )


def _add(store: Store, place_id: str, fetched: datetime, season: int = 2026, hidden: bool = False) -> None:
    status = Visibility.HIDDEN if hidden else Visibility.VISIBLE
    display = Display(place_id, Coordinates(22.07, -159.32, fetched), status, 0, 0, fetched, "client")
    store.create_display(season, display, None)


def _found(place_id: str, lat: float = 22.08) -> GeocodeResult:
    return GeocodeResult(place_id, "address, never stored", lat, -159.33, False)


def _coords(store: Store, place_id: str, season: int = 2026) -> Coordinates | None:
    display = store.get_display(season, place_id)
    assert display is not None
    return display.coords


def test_stale_displays_are_refreshed_and_fresh_ones_untouched(refresh_ctx, store, geocoder, metric_lines):
    _add(store, PLACE_ID, STALE)
    _add(store, OTHER_PLACE_ID, FRESH)
    geocoder.refreshed[PLACE_ID] = _found(PLACE_ID)
    counts = handle_refresh(refresh_ctx, plenty_of_time)
    assert counts["refreshed"] == 1
    assert counts["failed"] == 0
    assert geocoder.calls == [("refresh", PLACE_ID)]
    assert _coords(store, PLACE_ID) == Coordinates(22.08, -159.33, NOW)
    assert _coords(store, OTHER_PLACE_ID) == Coordinates(22.07, -159.32, FRESH)
    assert metric_counts(metric_lines) == {"CoordsRefreshed": 1, "RefreshSucceeded": 1}


def test_past_seasons_and_hidden_displays_are_refreshed_too(refresh_ctx, store, geocoder):
    later = NOW + timedelta(days=365)  # season 2027
    refresh_ctx.clock.now = later
    _add(store, PLACE_ID, later - timedelta(days=30), season=2026, hidden=True)
    _add(store, OTHER_PLACE_ID, later - timedelta(days=26), season=2027)
    geocoder.refreshed[PLACE_ID] = _found(PLACE_ID)
    geocoder.refreshed[OTHER_PLACE_ID] = _found(OTHER_PLACE_ID)
    counts = handle_refresh(refresh_ctx, plenty_of_time)
    assert counts["refreshed"] == 2
    # Oldest first.
    assert geocoder.calls == [("refresh", PLACE_ID), ("refresh", OTHER_PLACE_ID)]
    assert _coords(store, PLACE_ID, season=2026) == Coordinates(22.08, -159.33, later)


def test_a_retired_place_id_is_hidden_without_coordinates_and_emailed(
    refresh_ctx, store, geocoder, alert_messages
):
    _add(store, PLACE_ID, STALE)
    geocoder.refreshed[PLACE_ID] = PlaceRetiredError("NOT_FOUND")
    counts = handle_refresh(refresh_ctx, plenty_of_time)
    assert counts["retired"] == 1
    assert counts["failed"] == 0
    display = store.get_display(2026, PLACE_ID)
    assert display is not None
    assert display.status is Visibility.HIDDEN
    assert display.coords is None
    (message,) = alert_messages()
    assert PLACE_ID in message
    assert f"scripts/moderate --stage test --season 2026 delete display {PLACE_ID}" in message


def test_a_new_place_id_keeps_the_key_and_is_emailed(refresh_ctx, store, geocoder, alert_messages):
    _add(store, PLACE_ID, STALE)
    geocoder.refreshed[PLACE_ID] = _found("ChIJreissuedPlace01")
    counts = handle_refresh(refresh_ctx, plenty_of_time)
    assert counts["refreshed"] == 1
    assert counts["place_id_changed"] == 1
    assert _coords(store, PLACE_ID) == Coordinates(22.08, -159.33, NOW)
    (message,) = alert_messages()
    assert "ChIJreissuedPlace01" in message
    assert PLACE_ID in message


def test_any_other_answer_changes_nothing_and_fails_the_run(
    refresh_ctx, store, geocoder, metric_lines, alert_messages, caplog
):
    _add(store, PLACE_ID, STALE)
    geocoder.refreshed[PLACE_ID] = PlaceLookupError("ZERO_RESULTS")
    caplog.set_level(logging.INFO)
    with pytest.raises(RefreshFailedError):
        handle_refresh(refresh_ctx, plenty_of_time)
    assert _coords(store, PLACE_ID) == Coordinates(22.07, -159.32, STALE)
    assert store.get_display(2026, PLACE_ID).status is Visibility.VISIBLE
    assert metric_counts(metric_lines) == {"CoordsRefreshed": 0}
    assert alert_messages() == []
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert any(PLACE_ID in r.getMessage() and r.exc_info for r in errors)
    assert any(r.getMessage().startswith("refresh.failed") and r.exc_info for r in errors)
    ends = [r.getMessage() for r in caplog.records if r.getMessage().startswith("request.end")]
    assert len(ends) == 1
    assert "status=failed" in ends[0]


def test_repeated_outages_stop_the_run(refresh_ctx, store, geocoder):
    place_ids = [f"ChIJoutagePlace{n:04d}" for n in range(MAX_CONSECUTIVE_OUTAGES + 2)]
    for offset, place_id in enumerate(place_ids):
        _add(store, place_id, STALE - timedelta(minutes=offset))
        geocoder.refreshed[place_id] = GeocodeUnavailableError("OVER_QUERY_LIMIT")
    summary = run_refresh(refresh_ctx, plenty_of_time)
    assert len(geocoder.calls) == MAX_CONSECUTIVE_OUTAGES
    assert summary.failed == len(place_ids)


def test_running_out_of_time_fails_the_run_and_names_what_was_not_tried(
    refresh_ctx, store, geocoder, caplog
):
    _add(store, PLACE_ID, STALE)
    summary = run_refresh(refresh_ctx, lambda: 5.0)
    assert geocoder.calls == []
    assert summary.failed == 1
    (stopped,) = [r.getMessage() for r in caplog.records if r.getMessage().startswith("refresh.stopped")]
    assert f"2026/{PLACE_ID}" in stopped


def test_a_result_outside_kauai_changes_nothing_and_fails_the_run(
    refresh_ctx, store, geocoder, metric_lines, alert_messages
):
    _add(store, PLACE_ID, STALE)
    geocoder.refreshed[PLACE_ID] = oahu_result()
    with pytest.raises(RefreshFailedError):
        handle_refresh(refresh_ctx, plenty_of_time)
    assert _coords(store, PLACE_ID) == Coordinates(22.07, -159.32, STALE)
    assert "RefreshSucceeded" not in metric_counts(metric_lines)
    (message,) = alert_messages()
    assert f"display {PLACE_ID} outside Kauaʻi" in message


def test_a_store_error_on_one_display_fails_it_and_the_run_carries_on(
    refresh_ctx, store, geocoder, monkeypatch
):
    _add(store, PLACE_ID, STALE - timedelta(days=1))
    _add(store, OTHER_PLACE_ID, STALE)
    geocoder.refreshed[PLACE_ID] = _found(PLACE_ID)
    geocoder.refreshed[OTHER_PLACE_ID] = _found(OTHER_PLACE_ID)
    real_update = store.update_coordinates

    def throttled_for_the_first(season, place_id, coords, previous):
        if place_id == PLACE_ID:
            raise ClientError(
                {"Error": {"Code": "ThrottlingException", "Message": "slow down"}}, "UpdateItem"
            )
        return real_update(season, place_id, coords, previous)

    monkeypatch.setattr(store, "update_coordinates", throttled_for_the_first)
    summary = run_refresh(refresh_ctx, plenty_of_time)
    assert summary.failed == 1
    assert summary.refreshed == 1
    assert _coords(store, OTHER_PLACE_ID) == Coordinates(22.08, -159.33, NOW)


def test_an_owner_email_that_cannot_be_sent_fails_the_run(
    refresh_ctx, store, geocoder, metric_lines, caplog
):
    ctx = dataclasses.replace(
        refresh_ctx,
        alerts=Alerts(boto3.client("sns", region_name=REGION), "arn:aws:sns:us-west-2:123456789012:missing"),
    )
    _add(store, PLACE_ID, STALE)
    geocoder.refreshed[PLACE_ID] = PlaceRetiredError("NOT_FOUND")
    caplog.set_level(logging.INFO)
    with pytest.raises(ClientError):
        handle_refresh(ctx, plenty_of_time)
    assert "RefreshSucceeded" not in metric_counts(metric_lines)
    assert any(r.getMessage().startswith("refresh.failed") and r.exc_info for r in caplog.records)


def test_the_per_run_cap_takes_the_oldest_and_defers_the_rest(
    refresh_ctx, store, geocoder, topic_arn, shared
):
    ctx = dataclasses.replace(refresh_ctx, config=_config(topic_arn, shared, max_lookups=1))
    _add(store, PLACE_ID, STALE)
    _add(store, OTHER_PLACE_ID, STALE - timedelta(days=1))
    geocoder.refreshed[OTHER_PLACE_ID] = _found(OTHER_PLACE_ID)
    counts = handle_refresh(ctx, plenty_of_time)
    assert geocoder.calls == [("refresh", OTHER_PLACE_ID)]
    assert counts["deferred"] == 1
    assert counts["deferred_at_risk"] == 0
    assert counts["failed"] == 0


def test_deferring_a_display_close_to_googles_limit_fails_the_run(
    refresh_ctx, store, geocoder, topic_arn, shared, metric_lines
):
    ctx = dataclasses.replace(refresh_ctx, config=_config(topic_arn, shared, max_lookups=1))
    _add(store, PLACE_ID, NOW - timedelta(days=DEFERRED_ALARM_AGE_DAYS, hours=1))
    _add(store, OTHER_PLACE_ID, NOW - timedelta(days=DEFERRED_ALARM_AGE_DAYS, hours=2))
    geocoder.refreshed[OTHER_PLACE_ID] = _found(OTHER_PLACE_ID)
    with pytest.raises(RefreshFailedError):
        handle_refresh(ctx, plenty_of_time)
    assert geocoder.calls == [("refresh", OTHER_PLACE_ID)]
    assert metric_counts(metric_lines) == {"CoordsRefreshed": 1}


def test_a_display_changed_during_the_run_is_skipped(refresh_ctx, store, geocoder, monkeypatch):
    _add(store, PLACE_ID, STALE)
    geocoder.refreshed[PLACE_ID] = _found(PLACE_ID)
    monkeypatch.setattr(store, "update_coordinates", lambda *args: False)
    counts = handle_refresh(refresh_ctx, plenty_of_time)
    assert counts["skipped"] == 1
    assert counts["failed"] == 0


def test_entry_and_exit_logs_pair_with_a_run_id(refresh_ctx, caplog):
    caplog.set_level(logging.INFO)
    handle_refresh(refresh_ctx, plenty_of_time)
    start = [r.getMessage() for r in caplog.records if r.getMessage().startswith("request.start")]
    end = [r.getMessage() for r in caplog.records if r.getMessage().startswith("request.end")]
    assert len(start) == len(end) == 1
    run_id = start[0].split("correlation_id=")[1].split()[0]
    assert f"correlation_id={run_id}" in end[0]
    assert "status=ok duration_ms=" in end[0]
