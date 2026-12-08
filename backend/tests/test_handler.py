"""The Lambda entry point: builds its context from the environment at import and answers a request."""

from __future__ import annotations

import importlib
import json

import pytest

from holiday_lights.config import ConfigError
from tests.conftest import APP_SECRET, GOOGLE_SECRET, TABLE, body_of, make_event


def _set_env(monkeypatch: pytest.MonkeyPatch, topic_arn: str) -> None:
    for name, value in {
        "STAGE": "test",
        "APP_VERSION": "abc1234",
        "TABLE_NAME": TABLE,
        "GOOGLE_SECRET_ID": GOOGLE_SECRET,
        "APP_SECRET_ID": APP_SECRET,
        "ALERT_TOPIC_ARN": topic_arn,
        "RATE_LIMITS": json.dumps({"geocode": 30, "displays": 10, "notes": 20, "reports": 10}),
    }.items():
        monkeypatch.setenv(name, value)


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
