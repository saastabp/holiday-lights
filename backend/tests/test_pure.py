"""Pure modules: season rule, geometry, text normalisation, request validation, config parsing."""

from __future__ import annotations

import base64
import json
import re
from datetime import datetime

import pytest

from holiday_lights.config import ConfigError, SharedSettings, parse_rate_limits
from holiday_lights.errors import ApiError, ErrorCode
from holiday_lights.geo import Bounds, distance_m
from holiday_lights.rate_limit import RateAction, client_hash
from holiday_lights.routes.shapes import summarize
from holiday_lights.season import season_for
from holiday_lights.validation import (
    ReportTargetType,
    normalize_text,
    parse_add_display_request,
    parse_add_note_request,
    parse_geocode_request,
    parse_json_body,
    parse_report_request,
    parse_season,
)
from tests.conftest import REPO_ROOT

SEASON_CASES = json.loads((REPO_ROOT / "shared" / "season-cases.json").read_text(encoding="utf-8"))
# The frontend tests use the same cases, so the two normalisers can't drift apart.
TEXT_CASES = json.loads((REPO_ROOT / "shared" / "text-cases.json").read_text(encoding="utf-8"))["cases"]
CODE_POINT = re.compile(r"\{U\+([0-9A-F]{4,6})\}")


@pytest.mark.parametrize("case", SEASON_CASES, ids=[c["case"] for c in SEASON_CASES])
def test_season_rule_matches_shared_cases(case, shared: SharedSettings):
    moment = datetime.fromisoformat(case["utc"])
    assert season_for(moment, shared.season.timezone, shared.season.start_month) == case["season"]


def test_season_rule_rejects_naive_time():
    with pytest.raises(ValueError, match="timezone-aware"):
        season_for(datetime(2026, 12, 1), "Pacific/Honolulu", 7)  # noqa: DTZ001 -- naive on purpose


def test_bounds_and_distance(shared: SharedSettings):
    box = shared.region.bounds
    assert box.contains(22.07, -159.32)  # Kapaʻa
    assert not box.contains(21.30, -157.85)  # Honolulu
    assert Bounds(0, 0, 1, 1).contains(1, 1)  # edges count
    assert distance_m(22.0, -159.5, 22.0, -159.5) == 0
    assert 25 < distance_m(22.0, -159.5, 22.00025, -159.5) < 30


def _code_points(text: str) -> str:
    """Expand the ``{U+XXXX}`` notation of shared/text-cases.json."""
    return CODE_POINT.sub(lambda match: chr(int(match[1], 16)), text)


@pytest.mark.parametrize("case", TEXT_CASES, ids=[c["case"] for c in TEXT_CASES])
def test_normalize_text_matches_shared_cases(case):
    assert normalize_text(_code_points(case["input"])) == _code_points(case["expected"])


def test_summarize_cuts_at_word_boundary():
    assert summarize("short", 80) == "short"
    assert summarize("Huge reindeer on the roof and a lit palm", 20) == "Huge reindeer on…"
    assert len(summarize("x" * 200, 80)) == 80


class TestJsonBody:
    def test_accepts_object(self):
        parsed = parse_json_body('{"a": 1}', is_base64=False, content_type="application/json", max_bytes=100)
        assert parsed == {"a": 1}

    def test_accepts_base64(self):
        raw = base64.b64encode(b'{"a": 1}').decode()
        content_type = "application/json; charset=utf-8"
        assert parse_json_body(raw, is_base64=True, content_type=content_type, max_bytes=100) == {"a": 1}

    @pytest.mark.parametrize(
        ("body", "content_type", "max_bytes"),
        [
            ('{"a": 1}', "text/plain", 100),
            ('{"a": 1}', None, 100),
            (None, "application/json", 100),
            ('{"a": "' + "x" * 200 + '"}', "application/json", 100),
            ("not json", "application/json", 100),
            ("[1, 2]", "application/json", 100),
        ],
    )
    def test_rejects(self, body, content_type, max_bytes):
        with pytest.raises(ApiError) as info:
            parse_json_body(body, is_base64=False, content_type=content_type, max_bytes=max_bytes)
        assert info.value.code is ErrorCode.VALIDATION_FAILED


class TestGeocodeRequest:
    def test_modes(self, shared: SharedSettings):
        limits = shared.limits
        assert parse_geocode_request({"placeId": "ChIJabcdefghij"}, limits).place_id == "ChIJabcdefghij"
        assert parse_geocode_request({"address": " Kuhio  Hwy "}, limits).address == "Kuhio Hwy"
        located = parse_geocode_request({"lat": 22.1, "lng": -159.4}, limits)
        assert (located.lat, located.lng) == (22.1, -159.4)

    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"placeId": "ChIJabcdefghij", "address": "x"},
            {"lat": 22.1},
            {"lat": True, "lng": -159.4},
            {"lat": "22", "lng": -159.4},
            {"placeId": "bad id!"},
            {"address": "   "},
            {"address": "x" * 500},
            {"address": "x", "extra": 1},
        ],
    )
    def test_rejects(self, body, shared: SharedSettings):
        with pytest.raises(ApiError):
            parse_geocode_request(body, shared.limits)


def test_add_display_and_note_requests(shared: SharedSettings):
    limits = shared.limits
    request = parse_add_display_request({"placeId": "ChIJabcdefghij", "note": "  "}, limits)
    assert request.note is None
    too_long = "x" * (limits.note_max_chars + 1)
    with pytest.raises(ApiError):
        parse_add_display_request({"placeId": "ChIJabcdefghij", "note": too_long}, limits)
    assert parse_add_note_request({"text": "Lovely"}, limits).text == "Lovely"
    with pytest.raises(ApiError):
        parse_add_note_request({"text": ""}, limits)
    with pytest.raises(ApiError):
        parse_add_note_request({}, limits)


class TestReportRequest:
    def test_valid(self, shared: SharedSettings):
        target = {"type": "note", "id": "20261207T1-abcd"}
        report = parse_report_request(
            {"placeId": "ChIJabcdefghij", "target": target, "reason": "other"},
            shared.limits,
            shared.report_reasons,
        )
        assert report.target_type is ReportTargetType.NOTE
        assert report.details is None

    @pytest.mark.parametrize(
        "body",
        [
            {"placeId": "ChIJabcdefghij", "target": {"type": "display"}, "reason": "nope"},
            {"placeId": "ChIJabcdefghij", "target": {"type": "display", "id": "abcdefgh"}, "reason": "other"},
            {"placeId": "ChIJabcdefghij", "target": {"type": "note"}, "reason": "other"},
            {"placeId": "ChIJabcdefghij", "target": {"type": "house"}, "reason": "other"},
            {"placeId": "ChIJabcdefghij", "target": "display", "reason": "other"},
            {"placeId": "bad", "target": {"type": "display"}, "reason": "other"},
        ],
    )
    def test_rejects(self, body, shared: SharedSettings):
        with pytest.raises(ApiError):
            parse_report_request(body, shared.limits, shared.report_reasons)


def test_parse_season():
    assert parse_season(None, current=2027, first=2026) == 2027
    assert parse_season("2026", current=2027, first=2026) == 2026
    for bad in ("2025", "2028", "26", "abcd"):
        with pytest.raises(ApiError):
            parse_season(bad, current=2027, first=2026)


def test_rate_limit_config_and_client_hash():
    limits = parse_rate_limits('{"geocode": 30, "displays": 10, "notes": 20, "reports": 10, "photos": 20}')
    assert limits[RateAction.NOTES] == 20
    assert limits[RateAction.PHOTOS] == 20
    for raw in (
        "[]",
        "{",
        '{"geocode": 30}',
        '{"geocode": 30, "displays": 10, "notes": 20, "reports": 10}',
        '{"geocode": 0, "displays": 1, "notes": 1, "reports": 1, "photos": 1}',
    ):
        with pytest.raises(ConfigError):
            parse_rate_limits(raw)
    first = client_hash("salt-a", "203.0.113.7")
    assert first == client_hash("salt-a", "203.0.113.7")
    assert first != client_hash("salt-b", "203.0.113.7")
    assert "203.0.113.7" not in first
