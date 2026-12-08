"""The Geocoding API client: parsing, status handling, failures, and that the key is never logged."""

from __future__ import annotations

import json
import logging
import traceback
from dataclasses import dataclass, field
from typing import Any, cast

import pytest
import urllib3

from holiday_lights.config import SharedSettings
from holiday_lights.google_geocode import (
    GeocodeUnavailableError,
    GoogleGeocoder,
    PlaceLookupError,
    PlaceRetiredError,
)
from tests.conftest import SERVER_KEY


@dataclass
class StubResponse:
    status: int
    data: bytes


@dataclass
class StubPool:
    """Stands in for urllib3.PoolManager; returns one canned response or raises."""

    response: StubResponse | None = None
    error: Exception | None = None
    requests: list[dict[str, Any]] = field(default_factory=list)

    def request(self, method: str, url: str, **kwargs: Any) -> StubResponse:
        self.requests.append({"method": method, "url": url, **kwargs})
        if self.error is not None:
            raise self.error
        assert self.response is not None
        return self.response


def _google(status: str, results: list[dict[str, Any]] | None = None, http_status: int = 200) -> StubResponse:
    return StubResponse(http_status, json.dumps({"status": status, "results": results or []}).encode())


RESULT = {
    "place_id": "ChIJtestPlaceId0001",
    "formatted_address": "4-1234 Kuhio Hwy, Kapaʻa, HI 96746, USA",
    "geometry": {"location": {"lat": 22.07, "lng": -159.32}},
    "partial_match": True,
}


def _client(pool: StubPool, shared: SharedSettings) -> GoogleGeocoder:
    return GoogleGeocoder(cast(urllib3.PoolManager, pool), lambda: SERVER_KEY, shared.region)


def test_address_lookup_parses_results_and_never_logs_the_key(shared, caplog):
    pool = StubPool(_google("OK", [RESULT, {"place_id": "broken"}]))
    caplog.set_level(logging.DEBUG)
    results = _client(pool, shared).by_address("Kuhio Hwy")
    assert [r.place_id for r in results] == ["ChIJtestPlaceId0001"]
    assert results[0].partial_match is True
    sent = pool.requests[0]["fields"]
    assert sent["components"] == shared.region.geocode_components
    assert sent["key"] == SERVER_KEY
    assert SERVER_KEY not in caplog.text
    assert "latency_ms=" in caplog.text


@pytest.mark.parametrize("status", ["ZERO_RESULTS", "NOT_FOUND", "INVALID_REQUEST"])
def test_no_match_statuses_return_empty(status, shared):
    assert _client(StubPool(_google(status)), shared).by_place_id("ChIJtestPlaceId0001") == []


@pytest.mark.parametrize(
    "pool",
    [
        StubPool(_google("OVER_QUERY_LIMIT")),
        StubPool(_google("REQUEST_DENIED")),
        StubPool(StubResponse(200, b"not json")),
        StubPool(StubResponse(502, b"")),
        StubPool(error=urllib3.exceptions.MaxRetryError(None, "/", "timeout")),  # type: ignore[arg-type]
    ],
)
def test_failures_raise_unavailable(pool, shared, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(GeocodeUnavailableError):
        _client(pool, shared).by_location(22.07, -159.32)
    assert SERVER_KEY not in caplog.text


class TestRefreshPlace:
    """The refresh job's lookup keeps NOT_FOUND apart from every other answer (PLAN §7.3)."""

    def test_ok_returns_the_first_result(self, shared):
        pool = StubPool(_google("OK", [RESULT]))
        assert _client(pool, shared).refresh_place("ChIJtestPlaceId0001").place_id == "ChIJtestPlaceId0001"
        assert pool.requests[0]["fields"]["place_id"] == "ChIJtestPlaceId0001"

    def test_not_found_means_retired(self, shared):
        with pytest.raises(PlaceRetiredError):
            _client(StubPool(_google("NOT_FOUND")), shared).refresh_place("ChIJtestPlaceId0001")

    @pytest.mark.parametrize(
        "pool",
        [
            StubPool(_google("ZERO_RESULTS")),
            StubPool(_google("INVALID_REQUEST")),
            StubPool(_google("OK", [{"place_id": "broken"}])),
        ],
    )
    def test_no_usable_answer_is_a_lookup_error(self, pool, shared):
        with pytest.raises(PlaceLookupError):
            _client(pool, shared).refresh_place("ChIJtestPlaceId0001")

    @pytest.mark.parametrize(
        "status", ["OVER_QUERY_LIMIT", "OVER_DAILY_LIMIT", "REQUEST_DENIED", "UNKNOWN_ERROR"]
    )
    def test_outages_are_unavailable(self, status, shared):
        with pytest.raises(GeocodeUnavailableError):
            _client(StubPool(_google(status)), shared).refresh_place("ChIJtestPlaceId0001")


def test_transport_error_keeps_the_key_out_of_the_logged_traceback(shared):
    # urllib3 puts the full request URL, key included, in its error message.
    url = f"/maps/api/geocode/json?address=x&key={SERVER_KEY}"
    pool = StubPool(error=urllib3.exceptions.MaxRetryError(None, url, "timeout"))  # type: ignore[arg-type]
    with pytest.raises(GeocodeUnavailableError) as excinfo:
        _client(pool, shared).by_address("x")
    # What logger.exception would write for this error, chained causes included.
    assert SERVER_KEY not in "".join(traceback.format_exception(excinfo.value))
