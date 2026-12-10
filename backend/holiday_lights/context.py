"""Each Lambda's shared dependencies, built once per container."""

from __future__ import annotations

import functools
import ipaddress
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import boto3
import urllib3
from botocore.config import Config

from holiday_lights.alerts import Alerts
from holiday_lights.claude_auth import build_claude_client, check_environment, sts_token_provider
from holiday_lights.config import (
    ApiConfig,
    ConfigError,
    DashboardConfig,
    NoteScreeningConfig,
    NoteScreeningMode,
    ProcessorConfig,
    RefreshConfig,
    RegionSettings,
    ScreeningMode,
    load_api_config,
    load_dashboard_config,
    load_processor_config,
    load_refresh_config,
)
from holiday_lights.errors import ApiError, ErrorCode
from holiday_lights.google_geocode import Geocoder, GoogleGeocoder, PlaceRefresher
from holiday_lights.media import S3_CLIENT_CONFIG, MediaBucket
from holiday_lights.note_screening import ClaudeNoteScreener, NoteScreener, OffNoteScreener
from holiday_lights.obs import Metrics
from holiday_lights.rate_limit import RateLimiter, client_hash, client_key
from holiday_lights.season import local_date, season_for
from holiday_lights.secret_cache import SecretCache
from holiday_lights.store import Store
from holiday_lights.web import VIEWER_ADDRESS_HEADER, Request

if TYPE_CHECKING:
    from holiday_lights.screening import Screener

logger = logging.getLogger(__name__)

# AWS SDK calls: fail fast inside the api Lambda's 15 s timeout, with the SDK's standard retries.
AWS_CLIENT_CONFIG = Config(connect_timeout=2, read_timeout=3, retries={"mode": "standard", "max_attempts": 3})
# The api Lambda's identity token for a note's Claude call: one short attempt, since the author is waiting
# and a failure only holds the note (PLAN §7.5).
NOTE_STS_CLIENT_CONFIG = Config(
    connect_timeout=1, read_timeout=2, retries={"mode": "standard", "max_attempts": 1}
)
GOOGLE_KEY_FIELD = "serverKey"
ORIGIN_VERIFY_FIELD = "originVerify"
IP_HASH_SALT_FIELD = "ipHashSalt"


def utc_now() -> datetime:
    """Return the current time in UTC.

    Returns
    -------
    datetime
        Timezone-aware now.
    """
    return datetime.now(UTC)


@dataclass(frozen=True)
class AppContext:
    """Everything a route needs; tests build one with fakes.

    Parameters
    ----------
    config : ApiConfig
        Configuration.
    store : Store
        Table access.
    geocoder : Geocoder
        Google lookups.
    rate_limiter : RateLimiter
        Per-client limits.
    alerts : Alerts
        Owner notices.
    secrets : SecretCache
        Secret values.
    metrics : Metrics
        Custom metrics.
    clock : Callable[[], datetime]
        Current time (UTC).
    media : MediaBucket
        The media bucket, for presigned uploads.
    note_screener : NoteScreener
        Claude, or the ``off`` screener that publishes every note (PLAN §7.5).
    """

    config: ApiConfig
    store: Store
    geocoder: Geocoder
    rate_limiter: RateLimiter
    alerts: Alerts
    secrets: SecretCache
    metrics: Metrics
    clock: Callable[[], datetime]
    media: MediaBucket
    note_screener: NoteScreener

    def local_day(self, moment: datetime) -> str:
        """Return the date of a moment on Kauaʻi, which the daily note screening cap counts by.

        Parameters
        ----------
        moment : datetime
            Timezone-aware moment.

        Returns
        -------
        str
            ``yyyy-mm-dd``.
        """
        return local_date(moment, self.config.shared.season.timezone)

    def season_of(self, moment: datetime) -> int:
        """Return the season a moment belongs to.

        Parameters
        ----------
        moment : datetime
            Timezone-aware moment.

        Returns
        -------
        int
            Season year.
        """
        season = self.config.shared.season
        return season_for(moment, season.timezone, season.start_month)

    def current_season(self) -> int:
        """Return the current season.

        Returns
        -------
        int
            Season year.
        """
        return self.season_of(self.clock())

    def origin_verify_value(self) -> str:
        """Return the secret header value CloudFront adds to every API request.

        Returns
        -------
        str
            The expected ``X-Origin-Verify`` value.
        """
        return self.secrets.field(self.config.app_secret_id, ORIGIN_VERIFY_FIELD)

    def client_hash(self, request: Request) -> str:
        """Return the hashed client IP from the header CloudFront sets.

        Parameters
        ----------
        request : Request
            The request (already origin-verified, so the header can be trusted).

        Returns
        -------
        str
            Keyed hash of the client IP (of its /64 for IPv6).

        Raises
        ------
        ApiError
            ``forbidden`` if the header is missing or not an IP address.
        """
        raw = request.headers.get(VIEWER_ADDRESS_HEADER)
        ip_text = raw.rsplit(":", 1)[0].strip("[]") if raw else ""
        try:
            ip = ipaddress.ip_address(ip_text)
        except ValueError as exc:
            logger.warning("authz.client decision=denied reason=no_viewer_address")
            raise ApiError(ErrorCode.FORBIDDEN, "Forbidden.") from exc
        salt = self.secrets.field(self.config.app_secret_id, IP_HASH_SALT_FIELD)
        hashed = client_hash(salt, client_key(ip))
        logger.info("request.client client=%s", hashed)
        return hashed


@dataclass(frozen=True)
class RefreshContext:
    """Everything the refresh job needs; tests build one with fakes.

    Parameters
    ----------
    config : RefreshConfig
        Configuration.
    store : Store
        Table access.
    refresher : PlaceRefresher
        Google place ID lookups.
    alerts : Alerts
        Owner notices.
    metrics : Metrics
        Custom metrics.
    clock : Callable[[], datetime]
        Current time (UTC).
    """

    config: RefreshConfig
    store: Store
    refresher: PlaceRefresher
    alerts: Alerts
    metrics: Metrics
    clock: Callable[[], datetime]


@dataclass(frozen=True)
class ProcessorContext:
    """Everything the photo processor needs; tests build one with a fake screener.

    Parameters
    ----------
    config : ProcessorConfig
        Configuration.
    store : Store
        Table access.
    media : MediaBucket
        The media bucket.
    screener : Screener
        Claude, or the manual screener.
    alerts : Alerts
        Owner notices.
    metrics : Metrics
        Custom metrics.
    clock : Callable[[], datetime]
        Current time (UTC).
    """

    config: ProcessorConfig
    store: Store
    media: MediaBucket
    screener: Screener
    alerts: Alerts
    metrics: Metrics
    clock: Callable[[], datetime]

    def local_day(self, moment: datetime) -> str:
        """Return the date of a moment on Kauaʻi, which the daily screening cap counts by.

        Parameters
        ----------
        moment : datetime
            Timezone-aware moment.

        Returns
        -------
        str
            ``yyyy-mm-dd``.
        """
        return local_date(moment, self.config.shared.season.timezone)


@dataclass(frozen=True)
class DashboardContext:
    """Everything the dashboard widget needs; tests build one against moto.

    Parameters
    ----------
    config : DashboardConfig
        Configuration.
    store : Store
        Table access (reads only).
    media : MediaBucket
        The media bucket, for temporary links to review copies.
    clock : Callable[[], datetime]
        Current time (UTC).
    """

    config: DashboardConfig
    store: Store
    media: MediaBucket
    clock: Callable[[], datetime]


def _google_geocoder(secrets: SecretCache, secret_id: str, region: RegionSettings) -> GoogleGeocoder:
    """Return the Geocoding client, reading the server key from the secret cache on each call."""
    return GoogleGeocoder(urllib3.PoolManager(), lambda: secrets.field(secret_id, GOOGLE_KEY_FIELD), region)


def _note_screener(settings: NoteScreeningConfig, session: boto3.session.Session) -> NoteScreener:
    """Return the ``api`` Lambda's note screener; in ``claude`` mode its client is built on the first note."""
    if settings.mode is NoteScreeningMode.OFF:
        return OffNoteScreener()
    if settings.anthropic is None:
        raise ConfigError("claude note screening needs the Anthropic federation IDs")
    sts = session.client("sts", config=NOTE_STS_CLIENT_CONFIG)
    make_client = functools.partial(build_claude_client, sts_token_provider(sts), settings.anthropic)
    return ClaudeNoteScreener(make_client, settings.model)


def build_api_context() -> AppContext:
    """Create the configuration and the shared AWS and HTTP clients for the ``api`` Lambda.

    Returns
    -------
    AppContext
        The context, reused across invocations of one container.

    Raises
    ------
    holiday_lights.config.ConfigError
        If the environment or the settings file is invalid, or a variable that would override Workload
        Identity Federation is set.
    """
    check_environment(os.environ)
    config = load_api_config()
    session = boto3.session.Session()
    note_screener = _note_screener(config.note_screening, session)
    logger.info(
        "api.start note_screening=%s model=%s", config.note_screening.mode, config.note_screening.model
    )
    secrets = SecretCache(session.client("secretsmanager", config=AWS_CLIENT_CONFIG))
    store = Store(session.client("dynamodb", config=AWS_CLIENT_CONFIG), config.table_name)
    return AppContext(
        config=config,
        store=store,
        geocoder=_google_geocoder(secrets, config.google_secret_id, config.shared.region),
        rate_limiter=RateLimiter(store, config.rate_limits, utc_now),
        alerts=Alerts(session.client("sns", config=AWS_CLIENT_CONFIG), config.alert_topic_arn),
        secrets=secrets,
        metrics=Metrics(config.metrics_namespace, config.stage),
        clock=utc_now,
        media=MediaBucket(session.client("s3", config=S3_CLIENT_CONFIG), config.media_bucket),
        note_screener=note_screener,
    )


def build_refresh_context() -> RefreshContext:
    """Create the configuration and the shared AWS and HTTP clients for the ``geocode-refresh`` Lambda.

    Returns
    -------
    RefreshContext
        The context, reused across invocations of one container.

    Raises
    ------
    holiday_lights.config.ConfigError
        If the environment or the settings file is invalid.
    """
    config = load_refresh_config()
    session = boto3.session.Session()
    secrets = SecretCache(session.client("secretsmanager", config=AWS_CLIENT_CONFIG))
    return RefreshContext(
        config=config,
        store=Store(session.client("dynamodb", config=AWS_CLIENT_CONFIG), config.table_name),
        refresher=_google_geocoder(secrets, config.google_secret_id, config.shared.region),
        alerts=Alerts(session.client("sns", config=AWS_CLIENT_CONFIG), config.alert_topic_arn),
        metrics=Metrics(config.metrics_namespace, config.stage),
        clock=utc_now,
    )


def build_processor_context() -> ProcessorContext:
    """Create the configuration, the AWS clients and the screener for the ``photo-processor`` Lambda.

    Returns
    -------
    ProcessorContext
        The context, reused across invocations of one container.

    Raises
    ------
    holiday_lights.config.ConfigError
        If the environment or the settings file is invalid, or a variable that would override Workload
        Identity Federation is set.
    """
    # Imported here, not at the top: it loads the Claude SDK, which the api Lambda loads only when it
    # screens its first note, so its cold start doesn't pay for it.
    from holiday_lights.screening import (
        CLIENT_MAX_RETRIES,
        CLIENT_TIMEOUT_SECONDS,
        ClaudeScreener,
        ManualScreener,
    )

    check_environment(os.environ)
    config = load_processor_config()
    session = boto3.session.Session()
    screener: Screener
    if config.screening_mode is ScreeningMode.CLAUDE:
        if config.anthropic is None:
            raise ConfigError("claude screening mode needs the Anthropic federation IDs")
        sts = session.client("sts", config=AWS_CLIENT_CONFIG)
        client = build_claude_client(
            sts_token_provider(sts),
            config.anthropic,
            timeout_seconds=CLIENT_TIMEOUT_SECONDS,
            max_retries=CLIENT_MAX_RETRIES,
        )
        screener = ClaudeScreener(client, config.screening_model)
    else:
        screener = ManualScreener()
    logger.info("processor.start mode=%s model=%s", config.screening_mode, config.screening_model)
    return ProcessorContext(
        config=config,
        store=Store(session.client("dynamodb", config=AWS_CLIENT_CONFIG), config.table_name),
        media=MediaBucket(session.client("s3", config=S3_CLIENT_CONFIG), config.media_bucket),
        screener=screener,
        alerts=Alerts(session.client("sns", config=AWS_CLIENT_CONFIG), config.alert_topic_arn),
        metrics=Metrics(config.metrics_namespace, config.stage),
        clock=utc_now,
    )


def build_dashboard_context() -> DashboardContext:
    """Create the configuration and the AWS clients for the ``dashboard-widget`` Lambda.

    Returns
    -------
    DashboardContext
        The context, reused across invocations of one container.

    Raises
    ------
    holiday_lights.config.ConfigError
        If the environment or the settings file is invalid.
    """
    config = load_dashboard_config()
    session = boto3.session.Session()
    return DashboardContext(
        config=config,
        store=Store(session.client("dynamodb", config=AWS_CLIENT_CONFIG), config.table_name),
        media=MediaBucket(session.client("s3", config=S3_CLIENT_CONFIG), config.media_bucket),
        clock=utc_now,
    )
