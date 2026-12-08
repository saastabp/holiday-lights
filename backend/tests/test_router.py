"""The API end to end through the router: origin check, routes, errors, rate limits and logging."""

from __future__ import annotations

import logging
import re
from datetime import timedelta

import boto3
import pytest

from holiday_lights.context import AppContext
from holiday_lights.google_geocode import GeocodeUnavailableError
from holiday_lights.obs import configure_logging
from holiday_lights.router import handle_api_event
from holiday_lights.store import Visibility, display_sk
from tests.conftest import (
    CLIENT_IP,
    IP_SALT,
    ORIGIN_VERIFY,
    OTHER_PLACE_ID,
    PLACE_ID,
    REGION,
    SERVER_KEY,
    Clock,
    FakeGeocoder,
    body_of,
    kauai_result,
    make_event,
    oahu_result,
)


def call(ctx: AppContext, *args, **kwargs):
    return handle_api_event(ctx, make_event(*args, **kwargs))


def add(ctx: AppContext, geocoder: FakeGeocoder, place_id: str = PLACE_ID, note: str | None = "Big tree"):
    geocoder.by_place.setdefault(place_id, [kauai_result(place_id)])
    body: dict[str, object] = {"placeId": place_id}
    if note is not None:
        body["note"] = note
    return call(ctx, "POST /api/displays", body=body)


class TestOriginCheck:
    @pytest.mark.parametrize("origin", [None, "wrong-value"])
    def test_missing_or_wrong_header_is_forbidden_and_logged(self, ctx, origin, caplog):
        caplog.set_level(logging.INFO)
        response = call(ctx, "GET /api/health", origin=origin)
        assert response["statusCode"] == 403
        assert body_of(response)["error"]["code"] == "forbidden"
        assert "authz.origin decision=denied" in caplog.text

    def test_health(self, ctx):
        response = call(ctx, "GET /api/health")
        assert response["statusCode"] == 200
        assert body_of(response) == {"ok": True, "version": "test-version", "stage": "test"}
        assert response["headers"]["cache-control"] == "no-store"


def test_unknown_route_is_404(ctx):
    assert call(ctx, "GET /api/nothing")["statusCode"] == 404


class TestGeocode:
    def test_address_full_partial_and_several(self, ctx, geocoder):
        geocoder.by_text["Kuhio Hwy"] = [
            kauai_result(PLACE_ID, partial=True),
            kauai_result(OTHER_PLACE_ID),
            oahu_result(),
            kauai_result(PLACE_ID),
        ]
        response = call(ctx, "POST /api/geocode", body={"address": "Kuhio Hwy"})
        assert response["statusCode"] == 200
        candidates = body_of(response)["candidates"]
        assert [c["placeId"] for c in candidates] == [PLACE_ID, OTHER_PLACE_ID]
        assert candidates[0]["partialMatch"] is True

    def test_no_match(self, ctx):
        response = call(ctx, "POST /api/geocode", body={"address": "Nowhere"})
        assert response["statusCode"] == 422
        assert body_of(response)["error"]["code"] == "no_match"

    def test_only_outside_results(self, ctx, geocoder):
        geocoder.by_text["Honolulu"] = [oahu_result()]
        response = call(ctx, "POST /api/geocode", body={"address": "Honolulu"})
        assert body_of(response)["error"]["code"] == "outside_area"

    def test_location_outside_box_makes_no_google_call(self, ctx, geocoder):
        response = call(ctx, "POST /api/geocode", body={"lat": 21.3, "lng": -157.85})
        assert response["statusCode"] == 422
        assert body_of(response)["error"]["code"] == "outside_area"
        assert geocoder.calls == []

    def test_location_inside_box(self, ctx, geocoder):
        geocoder.nearest = [kauai_result()]
        response = call(ctx, "POST /api/geocode", body={"lat": 22.07, "lng": -159.32})
        assert body_of(response)["candidates"][0]["placeId"] == PLACE_ID

    def test_google_outage_is_503(self, ctx, geocoder, monkeypatch):
        def fail(address: str) -> list[object]:
            raise GeocodeUnavailableError("down")

        monkeypatch.setattr(geocoder, "by_address", fail)
        response = call(ctx, "POST /api/geocode", body={"address": "Kuhio Hwy"})
        assert response["statusCode"] == 503
        assert body_of(response)["error"]["code"] == "upstream_unavailable"


class TestDisplays:
    def test_add_list_and_details(self, ctx, geocoder):
        created = add(ctx, geocoder)
        assert created["statusCode"] == 201
        assert body_of(created)["created"] is True
        assert body_of(created)["display"]["summary"] == "Big tree"

        listed = call(ctx, "GET /api/displays")
        assert listed["headers"]["cache-control"] == "public, max-age=30"
        assert body_of(listed) == {
            "season": 2026,
            "displays": [
                {
                    "placeId": PLACE_ID,
                    "lat": 22.07,
                    "lng": -159.32,
                    "noteCount": 1,
                    "photoCount": 0,
                    "summary": "Big tree",
                }
            ],
        }
        details = body_of(call(ctx, "GET /api/displays/{placeId}", path={"placeId": PLACE_ID}))
        assert [n["text"] for n in details["notes"]] == ["Big tree"]
        assert details["photos"] == []

    def test_adding_an_existing_place_adds_the_note(self, ctx, geocoder):
        add(ctx, geocoder)
        again = add(ctx, geocoder, note="Even bigger this year")
        assert again["statusCode"] == 200
        body = body_of(again)
        assert body["created"] is False
        assert body["noteAdded"] is True
        # The reply describes the display as it now is, so the map can show it straight away.
        assert body["display"]["noteCount"] == 2
        assert body["display"]["summary"] == "Big tree"
        details = body_of(call(ctx, "GET /api/displays/{placeId}", path={"placeId": PLACE_ID}))
        assert len(details["notes"]) == 2

    def test_outside_area_is_refused(self, ctx, geocoder):
        geocoder.by_place[OTHER_PLACE_ID] = [oahu_result()]
        response = call(ctx, "POST /api/displays", body={"placeId": OTHER_PLACE_ID})
        assert body_of(response)["error"]["code"] == "outside_area"

    def test_hidden_place_cannot_be_added_again(self, ctx, geocoder):
        add(ctx, geocoder)
        ctx.store.set_status(2026, display_sk(PLACE_ID), Visibility.HIDDEN)
        assert add(ctx, geocoder)["statusCode"] == 403
        listed = body_of(call(ctx, "GET /api/displays"))
        assert listed["displays"] == []
        assert call(ctx, "GET /api/displays/{placeId}", path={"placeId": PLACE_ID})["statusCode"] == 404

    def test_add_note_route(self, ctx, geocoder):
        route = "POST /api/displays/{placeId}/notes"
        missing = call(ctx, route, path={"placeId": PLACE_ID}, body={"text": "Hi"})
        assert missing["statusCode"] == 404
        add(ctx, geocoder, note=None)
        response = call(ctx, route, path={"placeId": PLACE_ID}, body={"text": "Hi"})
        assert response["statusCode"] == 201
        assert body_of(response)["note"]["text"] == "Hi"

    def test_past_season_and_bad_year(self, ctx, geocoder, clock: Clock):
        add(ctx, geocoder)
        clock.now += timedelta(days=365)
        assert body_of(call(ctx, "GET /api/displays"))["displays"] == []
        assert len(body_of(call(ctx, "GET /api/displays", query={"year": "2026"}))["displays"]) == 1
        assert call(ctx, "GET /api/displays", query={"year": "1999"})["statusCode"] == 400


def test_rate_limit_returns_429_with_retry_after(ctx, geocoder, caplog):
    caplog.set_level(logging.INFO)
    limit = ctx.config.rate_limits["displays"]
    for _ in range(limit):
        assert add(ctx, geocoder, note=None)["statusCode"] in (200, 201)
    response = add(ctx, geocoder, note=None)
    assert response["statusCode"] == 429
    assert int(response["headers"]["retry-after"]) > 0
    assert "authz.rate_limit decision=denied" in caplog.text


def test_ipv6_addresses_in_one_64_share_a_limit(ctx, geocoder):
    geocoder.by_place[PLACE_ID] = [kauai_result()]
    limit = ctx.config.rate_limits["displays"]
    statuses = [
        call(
            ctx,
            "POST /api/displays",
            body={"placeId": PLACE_ID},
            headers={"cloudfront-viewer-address": f"2001:db8:1:2::{host:x}:46532"},
        )["statusCode"]
        for host in range(1, limit + 2)
    ]
    assert 429 not in statuses[:-1]
    assert statuses[-1] == 429


def test_missing_viewer_address_is_forbidden(ctx):
    event = make_event("POST /api/geocode", body={"address": "x"})
    del event["headers"]["cloudfront-viewer-address"]
    assert handle_api_event(ctx, event)["statusCode"] == 403


def test_report_is_stored_and_emailed(ctx, geocoder):
    sqs = boto3.client("sqs", region_name=REGION)
    queue_url = sqs.create_queue(QueueName="alerts")["QueueUrl"]
    attributes = sqs.get_queue_attributes(QueueUrl=queue_url, AttributeNames=["QueueArn"])["Attributes"]
    queue_arn = attributes["QueueArn"]
    boto3.client("sns", region_name=REGION).subscribe(
        TopicArn=ctx.config.alert_topic_arn, Protocol="sqs", Endpoint=queue_arn
    )
    response = call(
        ctx,
        "POST /api/reports",
        body={"placeId": PLACE_ID, "target": {"type": "display"}, "reason": "my_home", "details": "My house"},
    )
    assert response["statusCode"] == 202
    assert [r.reason for r in ctx.store.reports(2026)] == ["my_home"]
    messages = sqs.receive_message(QueueUrl=queue_url).get("Messages", [])
    assert len(messages) == 1
    assert "my_home" in messages[0]["Body"]


class TestLogging:
    def test_entry_and_exit_pair_with_correlation_id(self, ctx, caplog):
        caplog.set_level(logging.INFO)
        response = call(ctx, "GET /api/health", headers={"x-correlation-id": "test-corr-0001"})
        assert response["headers"]["x-correlation-id"] == "test-corr-0001"
        start = [r for r in caplog.records if r.getMessage().startswith("request.start")]
        end = [r for r in caplog.records if r.getMessage().startswith("request.end")]
        assert len(start) == len(end) == 1
        assert "correlation_id=test-corr-0001" in start[0].getMessage()
        assert re.search(r"status=200 duration_ms=\d+ correlation_id=test-corr-0001", end[0].getMessage())

    def test_bad_correlation_id_is_replaced(self, ctx):
        response = call(ctx, "GET /api/health", headers={"x-correlation-id": "bad id; drop table"})
        assert re.fullmatch(r"[0-9a-f-]{36}", response["headers"]["x-correlation-id"])

    def test_error_logs_body_and_traceback_at_error(self, ctx, caplog):
        caplog.set_level(logging.INFO)
        call(ctx, "POST /api/geocode", body={"address": ""}, headers={"x-correlation-id": "test-corr-0002"})
        errors = [r for r in caplog.records if r.levelno == logging.ERROR]
        assert len(errors) == 1
        assert errors[0].exc_info is not None
        assert "validation_failed" in errors[0].getMessage()
        assert "test-corr-0002" in errors[0].getMessage()

    def test_unexpected_exception_is_500_with_traceback(self, ctx, monkeypatch, caplog):
        def boom(season: int) -> list[object]:
            raise RuntimeError("boom")

        monkeypatch.setattr(ctx.store, "season_entries", boom)
        caplog.set_level(logging.INFO)
        response = call(ctx, "GET /api/displays")
        assert response["statusCode"] == 500
        assert "boom" not in response["body"]
        assert any(r.levelno == logging.ERROR and r.exc_info for r in caplog.records)

    def test_secrets_and_ip_never_logged(self, ctx, geocoder, caplog):
        configure_logging("DEBUG")
        caplog.set_level(logging.DEBUG)
        add(ctx, geocoder)
        call(ctx, "POST /api/geocode", body={"address": "Nowhere"})
        call(ctx, "GET /api/health", origin="SENTINEL-WRONG-ORIGIN")
        for secret in (SERVER_KEY, ORIGIN_VERIFY, IP_SALT, CLIENT_IP, "SENTINEL-WRONG-ORIGIN"):
            assert secret not in caplog.text
        assert "Big tree" not in caplog.text
