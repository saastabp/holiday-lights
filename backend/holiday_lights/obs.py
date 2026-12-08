"""Observability: correlation IDs on every log record, paired entry/exit request logs, and metrics."""

from __future__ import annotations

import json
import logging
import re
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum

CORRELATION_ID_PATTERN = re.compile(r"^[A-Za-z0-9-]{8,64}$")
# Shown on log records written outside any request.
NO_CORRELATION_ID = "-"
MS_PER_SECOND = 1000
# Library loggers held at WARNING whatever LOG_LEVEL says: at DEBUG they write request and response
# bodies, which include secret values (Secrets Manager) and keys in URLs.
QUIET_LOGGERS = ("boto3", "botocore", "urllib3")
QUIET_LEVEL = logging.WARNING
# Every metric has this one dimension, so dev and prod are counted apart.
STAGE_DIMENSION = "Stage"
COUNT_UNIT = "Count"

_correlation_id: ContextVar[str] = ContextVar("correlation_id", default=NO_CORRELATION_ID)
_factory_installed = False


def configure_logging(level: str) -> None:
    """Set the root log level, quieten chatty libraries, and add ``correlation_id`` to every record.

    The Lambda JSON log format writes extra record attributes as JSON keys, so every line carries the
    correlation ID without each call passing it. The AWS SDK and urllib3 loggers stay at WARNING even
    when ``level`` is DEBUG, because their debug output contains secret values. Safe to call more than
    once.

    Parameters
    ----------
    level : str
        Log level name, for example ``"INFO"``.
    """
    global _factory_installed  # the record factory is process-wide, so the guard is too
    logging.getLogger().setLevel(level.upper())
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(QUIET_LEVEL)
    if _factory_installed:
        return
    base_factory = logging.getLogRecordFactory()

    def factory(*args: object, **kwargs: object) -> logging.LogRecord:
        record = base_factory(*args, **kwargs)
        record.correlation_id = _correlation_id.get()
        return record

    logging.setLogRecordFactory(factory)
    _factory_installed = True


def resolve_correlation_id(candidate: str | None) -> str:
    """Return the client's correlation ID if it is well-formed, else a new one.

    Parameters
    ----------
    candidate : str or None
        Value of the ``X-Correlation-Id`` request header.

    Returns
    -------
    str
        A correlation ID matching ``CORRELATION_ID_PATTERN``.
    """
    if candidate is not None and CORRELATION_ID_PATTERN.fullmatch(candidate):
        return candidate
    return str(uuid.uuid4())


def current_correlation_id() -> str:
    """Return the correlation ID of the request being handled.

    Returns
    -------
    str
        The ID, or ``NO_CORRELATION_ID`` outside a request.
    """
    return _correlation_id.get()


def format_fields(fields: dict[str, object]) -> str:
    """Format identifiers as ``key=value`` pairs for a log line, skipping empty values.

    Parameters
    ----------
    fields : dict of str to object
        Non-sensitive identifiers only.

    Returns
    -------
    str
        Space-separated pairs.
    """
    return " ".join(f"{key}={value}" for key, value in fields.items() if value is not None and value != "")


@dataclass
class RequestOutcome:
    """Filled in by the handler and written in the exit log.

    Parameters
    ----------
    status : int or str
        HTTP status or outcome name.
    """

    status: int | str = "unset"


@contextmanager
def logged_request(
    logger: logging.Logger, operation: str, correlation_id: str, **fields: object
) -> Iterator[RequestOutcome]:
    """Log entry and exit of one request, with the correlation ID on every line in between.

    Parameters
    ----------
    logger : logging.Logger
        Logger to write to.
    operation : str
        Route or operation name.
    correlation_id : str
        The request's correlation ID.
    **fields : object
        Non-sensitive identifiers for the entry log (place ID, season, ...).

    Yields
    ------
    RequestOutcome
        Set ``status`` on it before the block ends; it goes in the exit log.

    Examples
    --------
    >>> log = logging.getLogger("example")
    >>> with logged_request(log, "GET /api/health", "abcd1234") as outcome:
    ...     outcome.status = 200
    """
    token = _correlation_id.set(correlation_id)
    started = time.perf_counter()
    outcome = RequestOutcome()
    logger.info(
        "request.start operation=%s correlation_id=%s %s", operation, correlation_id, format_fields(fields)
    )
    try:
        yield outcome
    finally:
        duration_ms = elapsed_ms(started)
        logger.info(
            "request.end operation=%s status=%s duration_ms=%d correlation_id=%s",
            operation,
            outcome.status,
            duration_ms,
            correlation_id,
        )
        _correlation_id.reset(token)


class Metric(StrEnum):
    """Custom metrics (PLAN §11); the alarms in ``infra/stack.yaml`` use these names."""

    DISPLAYS_CREATED = "DisplaysCreated"
    NOTES_CREATED = "NotesCreated"
    PHOTOS_UPLOADED = "PhotosUploaded"
    PHOTOS_APPROVED = "PhotosApproved"
    PHOTOS_REJECTED = "PhotosRejected"
    PHOTOS_REVIEW = "PhotosReview"
    RATE_LIMITED = "RateLimited"
    GOOGLE_ERRORS = "GoogleErrors"
    SCREENING_ERRORS = "ScreeningErrors"
    COORDS_REFRESHED = "CoordsRefreshed"
    REFRESH_SUCCEEDED = "RefreshSucceeded"


def _write_stdout_line(line: str) -> None:
    """Write one line to stdout, where Lambda passes JSON through for CloudWatch to read the metrics."""
    sys.stdout.write(f"{line}\n")
    sys.stdout.flush()


class Metrics:
    """Counts written as CloudWatch embedded metric format (EMF) lines, one line per count.

    Lambda sends stdout to CloudWatch Logs unchanged, and CloudWatch turns each EMF line into a metric, so
    counting needs no API call and no extra permission.

    Parameters
    ----------
    namespace : str
        CloudWatch namespace, from the ``METRICS_NAMESPACE`` environment variable.
    stage : str
        Deployment stage; the value of the ``Stage`` dimension.
    write : Callable[[str], None], optional
        Where each line goes; stdout by default, a list in tests.
    clock : Callable[[], float], optional
        Epoch seconds; injectable for tests.
    """

    def __init__(
        self,
        namespace: str,
        stage: str,
        write: Callable[[str], None] = _write_stdout_line,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._namespace = namespace
        self._stage = stage
        self._write = write
        self._clock = clock

    def count(self, metric: Metric, value: int = 1) -> None:
        """Record a count, tagged with the current correlation ID.

        Parameters
        ----------
        metric : Metric
            What is counted.
        value : int, optional
            How many; 1 by default. A 0 is recorded too, so a graph shows the run happened.
        """
        record = {
            "_aws": {
                "Timestamp": round(self._clock() * MS_PER_SECOND),
                "CloudWatchMetrics": [
                    {
                        "Namespace": self._namespace,
                        "Dimensions": [[STAGE_DIMENSION]],
                        "Metrics": [{"Name": metric.value, "Unit": COUNT_UNIT}],
                    }
                ],
            },
            STAGE_DIMENSION: self._stage,
            metric.value: value,
            "correlation_id": current_correlation_id(),
        }
        self._write(json.dumps(record, separators=(",", ":")))


def elapsed_ms(started: float) -> int:
    """Return whole milliseconds since a ``time.perf_counter()`` reading.

    Parameters
    ----------
    started : float
        Earlier ``time.perf_counter()`` value.

    Returns
    -------
    int
        Elapsed milliseconds.
    """
    return round((time.perf_counter() - started) * MS_PER_SECOND)
