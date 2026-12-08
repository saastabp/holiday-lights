"""The template and the code name the same routes, metrics and handlers, so neither can drift alone."""

from __future__ import annotations

import re

from holiday_lights.obs import Metric
from holiday_lights.router import ROUTES
from tests.conftest import REPO_ROOT

TEMPLATE = (REPO_ROOT / "infra" / "stack.yaml").read_text(encoding="utf-8")
# Metrics AWS publishes itself; every other metric an alarm reads must be one the code writes.
AWS_METRICS = {"Errors", "Throttles", "5xx"}


def test_every_route_is_declared_and_handled():
    declared = set(re.findall(r"^\s+RouteKey: (.+)$", TEMPLATE, re.MULTILINE))
    assert declared == set(ROUTES)


def test_alarms_only_read_metrics_the_code_writes():
    read = set(re.findall(r"^\s+MetricName: (\S+)$", TEMPLATE, re.MULTILINE)) - AWS_METRICS
    assert read
    assert read <= {metric.value for metric in Metric}


def test_every_lambda_handler_exists():
    handlers = re.findall(r"^\s+Handler: (\S+)$", TEMPLATE, re.MULTILINE)
    assert len(handlers) == 2
    for path in handlers:
        module, _, function = path.rpartition(".")
        # Importing a handler module builds its AWS clients, so read the file rather than import it.
        source = (REPO_ROOT / "backend" / f"{module.replace('.', '/')}.py").read_text(encoding="utf-8")
        assert re.search(rf"^def {function}\(", source, re.MULTILINE), path
