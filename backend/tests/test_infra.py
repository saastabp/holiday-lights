"""The template and the code name the same routes, metrics and handlers, so neither can drift alone."""

from __future__ import annotations

import json
import re

from holiday_lights.config import NoteScreeningMode
from holiday_lights.obs import Metric
from holiday_lights.router import ROUTES
from tests.conftest import REPO_ROOT

TEMPLATE = (REPO_ROOT / "infra" / "stack.yaml").read_text(encoding="utf-8")
API_JS = (REPO_ROOT / "frontend" / "js" / "api.js").read_text(encoding="utf-8")
MS_PER_SECOND = 1000
# Metrics AWS publishes itself; every other metric an alarm reads must be one the code writes.
AWS_METRICS = {"Errors", "Throttles", "5xx"}


def test_every_route_is_declared_and_handled():
    declared = set(re.findall(r"^\s+RouteKey: (.+)$", TEMPLATE, re.MULTILINE))
    assert declared == set(ROUTES)


def test_alarms_only_read_metrics_the_code_writes():
    read = set(re.findall(r"^\s+MetricName: (\S+)$", TEMPLATE, re.MULTILINE)) - AWS_METRICS
    assert read
    assert read <= {metric.value for metric in Metric}


def _block(name: str) -> str:
    """Return a template entry (a resource or parameter) at two spaces' indent, up to the next one."""
    match = re.search(rf"^  {name}:\n(.*?)(?=^  \S|^\S|\Z)", TEMPLATE, re.MULTILINE | re.DOTALL)
    assert match, name
    return match.group(1)


def test_the_api_function_gets_every_note_screening_setting():
    api = _block("ApiFunction")
    for name in (
        "NOTE_SCREENING_MODE",
        "SCREENING_MODEL",
        "DAILY_NOTE_SCREENING_CAP",
        "ANTHROPIC_FEDERATION_RULE_ID: !Ref AnthropicApiFederationRuleId",
        "ANTHROPIC_ORGANIZATION_ID",
        "ANTHROPIC_SERVICE_ACCOUNT_ID",
    ):
        assert name in api
    assert "sts:GetWebIdentityToken" in _block("ApiRole")


def test_each_stage_sets_an_allowed_note_screening_mode():
    allowed = re.search(r"AllowedValues: \[(.*)\]", _block("NoteScreeningMode"))
    assert allowed
    modes = {value.strip(" '") for value in allowed.group(1).split(",")}
    assert modes == {mode.value for mode in NoteScreeningMode}
    for stage in ("dev", "prod"):
        params = json.loads((REPO_ROOT / "infra" / "params" / f"{stage}.json").read_text(encoding="utf-8"))
        assert params["noteScreeningMode"] in modes, stage


def test_the_browser_waits_longer_than_the_api_lambda_can_run():
    lambda_timeout = re.search(r"^\s+Timeout: (\d+)$", _block("ApiFunction"), re.MULTILINE)
    browser = re.search(r"^const TIMEOUT_MS = (\d+);", API_JS, re.MULTILINE)
    assert lambda_timeout
    assert browser
    assert int(browser.group(1)) > int(lambda_timeout.group(1)) * MS_PER_SECOND


def test_every_lambda_handler_exists():
    handlers = re.findall(r"^\s+Handler: (\S+)$", TEMPLATE, re.MULTILINE)
    assert len(handlers) == 4
    for path in handlers:
        module, _, function = path.rpartition(".")
        # Importing a handler module builds its AWS clients, so read the file rather than import it.
        source = (REPO_ROOT / "backend" / f"{module.replace('.', '/')}.py").read_text(encoding="utf-8")
        assert re.search(rf"^def {function}\(", source, re.MULTILINE), path
