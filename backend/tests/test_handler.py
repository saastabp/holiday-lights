"""The Lambda entry points: each builds its context from the environment at import, then answers."""

from __future__ import annotations

import importlib
import json
from dataclasses import dataclass

import pytest

from holiday_lights.config import ConfigError
from tests.conftest import (
    APP_SECRET,
    GOOGLE_SECRET,
    METRICS_NAMESPACE,
    TABLE,
    body_of,
    make_event,
    metric_counts,
)


def _set_env(monkeypatch: pytest.MonkeyPatch, topic_arn: str) -> None:
    for name, value in {
        "STAGE": "test",
        "APP_VERSION": "abc1234",
        "TABLE_NAME": TABLE,
        "GOOGLE_SECRET_ID": GOOGLE_SECRET,
        "APP_SECRET_ID": APP_SECRET,
        "ALERT_TOPIC_ARN": topic_arn,
        "METRICS_NAMESPACE": METRICS_NAMESPACE,
        "RATE_LIMITS": json.dumps({"geocode": 30, "displays": 10, "notes": 20, "reports": 10}),
        "MAX_COORD_AGE_DAYS": "25",
        "MAX_LOOKUPS_PER_RUN": "300",
    }.items():
        monkeypatch.setenv(name, value)


@dataclass
class FakeLambdaContext:
    millis_left: int = 300_000

    def get_remaining_time_in_millis(self) -> int:
        return self.millis_left


def test_handler_answers_health(monkeypatch, topic_arn):
    _set_env(monkeypatch, topic_arn)
    module = importlib.import_module("holiday_lights.handlers.api")
    module = importlib.reload(module)
    response = module.handler(make_event("GET /api/health"), None)
    assert response["statusCode"] == 200
    assert body_of(response)["version"] == "abc1234"


def test_missing_environment_fails_at_start_up(monkeypatch, topic_arn):
    _set_env(monkeypatch, topic_arn)
    monkeypatch.delenv("TABLE_NAME")
    with pytest.raises(ConfigError, match="TABLE_NAME"):
        importlib.reload(importlib.import_module("holiday_lights.handlers.api"))


def test_refresh_handler_runs_with_nothing_stale(monkeypatch, topic_arn, capsys):
    _set_env(monkeypatch, topic_arn)
    module = importlib.reload(importlib.import_module("holiday_lights.handlers.geocode_refresh"))
    counts = module.handler({}, FakeLambdaContext())
    assert counts["stale"] == 0
    assert counts["failed"] == 0
    # The metrics go to stdout as EMF lines, the success one included.
    lines = capsys.readouterr().out.splitlines()
    assert metric_counts(lines) == {"CoordsRefreshed": 0, "RefreshSucceeded": 1}
    namespaces = {json.loads(line)["_aws"]["CloudWatchMetrics"][0]["Namespace"] for line in lines}
    assert namespaces == {METRICS_NAMESPACE}


@pytest.mark.parametrize("value", ["0", "-1", "soon", "2.5"])
def test_refresh_handler_rejects_a_bad_age_limit(monkeypatch, topic_arn, value):
    _set_env(monkeypatch, topic_arn)
    monkeypatch.setenv("MAX_COORD_AGE_DAYS", value)
    with pytest.raises(ConfigError, match="MAX_COORD_AGE_DAYS"):
        importlib.reload(importlib.import_module("holiday_lights.handlers.geocode_refresh"))
