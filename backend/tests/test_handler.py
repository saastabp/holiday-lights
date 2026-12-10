"""The Lambda entry points: each builds its context from the environment at import, then answers."""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from holiday_lights.claude_auth import SHADOWING_ENV_VARS
from holiday_lights.config import ConfigError
from holiday_lights.note_screening import ClaudeNoteScreener, OffNoteScreener
from tests.conftest import (
    APP_SECRET,
    GOOGLE_SECRET,
    MEDIA_BUCKET,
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
        "RATE_LIMITS": json.dumps({"geocode": 30, "displays": 10, "notes": 20, "reports": 10, "photos": 20}),
        "MEDIA_BUCKET": MEDIA_BUCKET,
        "MAX_COORD_AGE_DAYS": "25",
        "MAX_LOOKUPS_PER_RUN": "300",
        "NOTE_SCREENING_MODE": "off",
        "SCREENING_MODEL": "claude-haiku-5-5",
        "DAILY_NOTE_SCREENING_CAP": "1000",
    }.items():
        monkeypatch.setenv(name, value)
    for name in (*SHADOWING_ENV_VARS, *ANTHROPIC_ID_VARS):
        monkeypatch.delenv(name, raising=False)


BACKEND_DIR = Path(__file__).resolve().parents[1]
FEDERATION_IDS = {
    "ANTHROPIC_FEDERATION_RULE_ID": "fdrl_test",
    "ANTHROPIC_ORGANIZATION_ID": "00000000-0000-4000-8000-000000000000",
    "ANTHROPIC_SERVICE_ACCOUNT_ID": "svac_test",
}
ANTHROPIC_ID_VARS = tuple(FEDERATION_IDS)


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


def _set_processor_env(monkeypatch: pytest.MonkeyPatch, topic_arn: str, mode: str = "claude") -> None:
    for name, value in {
        "STAGE": "test",
        "TABLE_NAME": TABLE,
        "MEDIA_BUCKET": MEDIA_BUCKET,
        "ALERT_TOPIC_ARN": topic_arn,
        "METRICS_NAMESPACE": METRICS_NAMESPACE,
        "SCREENING_MODE": mode,
        "SCREENING_MODEL": "claude-haiku-5-5",
        "DAILY_SCREENING_CAP": "200",
        **FEDERATION_IDS,
    }.items():
        monkeypatch.setenv(name, value)
    for name in SHADOWING_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def test_processor_starts_in_claude_mode_without_calling_anyone(monkeypatch, topic_arn):
    _set_processor_env(monkeypatch, topic_arn)
    module = importlib.reload(importlib.import_module("holiday_lights.handlers.photo_processor"))
    assert module._CONTEXT.config.screening_mode == "claude"
    # An event with nothing for this bucket makes no calls at all.
    counts = module.handler({"Records": []}, None)
    assert sum(counts.values()) == 0


@pytest.mark.parametrize("name", SHADOWING_ENV_VARS)
def test_processor_refuses_to_start_with_a_credential_that_would_bypass_federation(
    monkeypatch, topic_arn, name
):
    _set_processor_env(monkeypatch, topic_arn)
    monkeypatch.setenv(name, "SENTINEL-SHADOW-0006")
    with pytest.raises(ConfigError, match=name):
        importlib.reload(importlib.import_module("holiday_lights.handlers.photo_processor"))


def test_processor_needs_every_federation_id_in_claude_mode_and_none_in_manual(monkeypatch, topic_arn):
    _set_processor_env(monkeypatch, topic_arn)
    monkeypatch.delenv("ANTHROPIC_SERVICE_ACCOUNT_ID")
    with pytest.raises(ConfigError, match="ANTHROPIC_SERVICE_ACCOUNT_ID"):
        importlib.reload(importlib.import_module("holiday_lights.handlers.photo_processor"))
    _set_processor_env(monkeypatch, topic_arn, mode="manual")
    for name in ANTHROPIC_ID_VARS:
        monkeypatch.delenv(name)
    module = importlib.reload(importlib.import_module("holiday_lights.handlers.photo_processor"))
    assert module._CONTEXT.config.anthropic is None
    monkeypatch.setenv("SCREENING_MODE", "auto")
    with pytest.raises(ConfigError, match="SCREENING_MODE"):
        importlib.reload(module)


def _reload_api() -> Any:
    return importlib.reload(importlib.import_module("holiday_lights.handlers.api"))


def test_api_starts_with_note_screening_off_and_no_federation_ids(monkeypatch, topic_arn):
    _set_env(monkeypatch, topic_arn)
    module = _reload_api()
    assert module._CONTEXT.config.note_screening.mode == "off"
    assert module._CONTEXT.config.note_screening.anthropic is None
    assert isinstance(module._CONTEXT.note_screener, OffNoteScreener)


def test_api_runs_off_with_only_the_shared_ids_before_its_rule_exists(monkeypatch, topic_arn):
    _set_env(monkeypatch, topic_arn)
    for name, value in FEDERATION_IDS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("ANTHROPIC_FEDERATION_RULE_ID", "")
    module = _reload_api()
    assert isinstance(module._CONTEXT.note_screener, OffNoteScreener)


def test_api_starts_in_claude_mode_without_calling_anyone(monkeypatch, topic_arn):
    _set_env(monkeypatch, topic_arn)
    monkeypatch.setenv("NOTE_SCREENING_MODE", "claude")
    for name, value in FEDERATION_IDS.items():
        monkeypatch.setenv(name, value)
    module = _reload_api()
    assert isinstance(module._CONTEXT.note_screener, ClaudeNoteScreener)
    # Map reads work as before; the client is built on the first note.
    assert module.handler(make_event("GET /api/health"), None)["statusCode"] == 200
    assert module._CONTEXT.note_screener._client is None


def test_api_needs_every_federation_id_in_claude_mode(monkeypatch, topic_arn):
    _set_env(monkeypatch, topic_arn)
    monkeypatch.setenv("NOTE_SCREENING_MODE", "claude")
    for name, value in FEDERATION_IDS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("ANTHROPIC_FEDERATION_RULE_ID")
    with pytest.raises(ConfigError, match="NOTE_SCREENING_MODE=claude .*ANTHROPIC_FEDERATION_RULE_ID"):
        _reload_api()
    monkeypatch.setenv("NOTE_SCREENING_MODE", "manual")
    with pytest.raises(ConfigError, match="NOTE_SCREENING_MODE must be one of: claude, off"):
        _reload_api()


@pytest.mark.parametrize("value", ["0", "-1", "many"])
def test_api_rejects_a_bad_note_screening_cap(monkeypatch, topic_arn, value):
    _set_env(monkeypatch, topic_arn)
    monkeypatch.setenv("DAILY_NOTE_SCREENING_CAP", value)
    with pytest.raises(ConfigError, match="DAILY_NOTE_SCREENING_CAP"):
        _reload_api()


@pytest.mark.parametrize("name", SHADOWING_ENV_VARS)
def test_api_refuses_to_start_with_a_credential_that_would_bypass_federation(monkeypatch, topic_arn, name):
    _set_env(monkeypatch, topic_arn)
    monkeypatch.setenv(name, "SENTINEL-SHADOW-0006")
    with pytest.raises(ConfigError, match=name):
        _reload_api()


def test_the_api_lambda_loads_no_claude_sdk_until_a_note_is_screened():
    # A fresh interpreter, since this one has the SDK loaded by other tests.
    script = (
        "import sys\n"
        "import holiday_lights.context, holiday_lights.router, holiday_lights.note_screening\n"
        "print('anthropic' in sys.modules)\n"
    )
    result = subprocess.run(  # noqa: S603 -- a fixed script on this interpreter
        [sys.executable, "-c", script], capture_output=True, text=True, check=True, cwd=BACKEND_DIR
    )
    assert result.stdout.strip() == "False"


@pytest.mark.parametrize("value", ["0", "-1", "soon", "2.5"])
def test_refresh_handler_rejects_a_bad_age_limit(monkeypatch, topic_arn, value):
    _set_env(monkeypatch, topic_arn)
    monkeypatch.setenv("MAX_COORD_AGE_DAYS", value)
    with pytest.raises(ConfigError, match="MAX_COORD_AGE_DAYS"):
        importlib.reload(importlib.import_module("holiday_lights.handlers.geocode_refresh"))
