"""Runtime configuration: the shared settings file plus the Lambda environment, as frozen dataclasses."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from urllib.parse import urlsplit

from holiday_lights.geo import Bounds
from holiday_lights.rate_limit import RateAction

# In the Lambda package, scripts/package copies shared/settings.json next to this module.
_PACKAGED_SETTINGS = Path(__file__).with_name("settings.json")
# In the repository (tests, local runs), the single source of truth.
_REPO_SETTINGS = Path(__file__).resolve().parents[2] / "shared" / "settings.json"
HTTPS_SCHEME = "https"


class ConfigError(Exception):
    """The settings file or the environment is missing a value or holds an invalid one."""


class ScreeningMode(StrEnum):
    """How the photo processor screens photos (``SCREENING_MODE``, from ``screeningMode`` in the params)."""

    CLAUDE = "claude"
    MANUAL = "manual"


class NoteScreeningMode(StrEnum):
    """How the ``api`` Lambda screens notes (``NOTE_SCREENING_MODE``, from ``noteScreeningMode``; §7.5)."""

    CLAUDE = "claude"
    # Published without a call, as before M5; a stage runs this until its federation rule exists.
    OFF = "off"


@dataclass(frozen=True)
class RegionSettings:
    """The map region.

    Parameters
    ----------
    name : str
        Display name of the region.
    bounds : Bounds
        The box new displays must fall inside.
    region_code : str
        CLDR region code used to bias Google lookups.
    geocode_components : str
        Geocoding API ``components`` filter.
    """

    name: str
    bounds: Bounds
    region_code: str
    geocode_components: str


@dataclass(frozen=True)
class SeasonSettings:
    """The season-year rule.

    Parameters
    ----------
    timezone : str
        IANA time zone the season months are counted in.
    start_month : int
        First month of a season.
    first_season : int
        The earliest season that can be viewed.
    """

    timezone: str
    start_month: int
    first_season: int


@dataclass(frozen=True)
class Limits:
    """Size and count limits shared with the frontend.

    Parameters
    ----------
    note_max_chars : int
        Longest note, in characters.
    notes_per_display : int
        Most notes one display can collect.
    report_details_max_chars : int
        Longest report details text.
    address_max_chars : int
        Longest typed address.
    summary_max_chars : int
        Longest card summary.
    geocode_max_candidates : int
        Most candidates returned by a lookup.
    request_body_max_bytes : int
        Largest accepted request body.
    nearby_duplicate_meters : int
        Displays this close to a candidate place are offered as possible duplicates.
    photo_content_type : str
        The one content type a photo upload may have.
    photo_min_bytes, photo_max_bytes : int
        Size range of an uploaded photo, enforced by the presigned POST policy.
    photo_max_edge_px : int
        Longest edge of an uploaded photo, in pixels.
    photos_per_request : int
        Most upload targets one request can ask for.
    approved_photos_per_display : int
        Most approved photos one display can hold.
    """

    note_max_chars: int
    notes_per_display: int
    report_details_max_chars: int
    address_max_chars: int
    summary_max_chars: int
    geocode_max_candidates: int
    request_body_max_bytes: int
    nearby_duplicate_meters: int
    photo_content_type: str
    photo_min_bytes: int
    photo_max_bytes: int
    photo_max_edge_px: int
    photos_per_request: int
    approved_photos_per_display: int


@dataclass(frozen=True)
class SharedSettings:
    """Everything in ``shared/settings.json`` that the backend uses.

    Parameters
    ----------
    region : RegionSettings
        The map region.
    season : SeasonSettings
        The season-year rule.
    limits : Limits
        Size and count limits.
    report_reasons : tuple of str
        Allowed report reasons.
    """

    region: RegionSettings
    season: SeasonSettings
    limits: Limits
    report_reasons: tuple[str, ...]


@dataclass(frozen=True)
class ApiConfig:
    """Configuration for the ``api`` Lambda.

    Parameters
    ----------
    stage : str
        Deployment stage, ``dev`` or ``prod``.
    app_version : str
        Version of the deployed code, shown by the health route.
    table_name : str
        DynamoDB table name.
    google_secret_id : str
        Secrets Manager ID of the Google keys.
    app_secret_id : str
        Secrets Manager ID of the app secrets (IP-hash salt, origin header).
    alert_topic_arn : str
        SNS topic for owner alerts.
    metrics_namespace : str
        CloudWatch namespace of the custom metrics.
    rate_limits : Mapping of RateAction to int
        Hourly request limit per client for each action.
    media_bucket : str
        S3 bucket that photo uploads go to (presigned POSTs are signed for it).
    shared : SharedSettings
        The shared settings.
    note_screening : NoteScreeningConfig
        How notes are screened before they are saved (PLAN §7.5).
    """

    stage: str
    app_version: str
    table_name: str
    google_secret_id: str
    app_secret_id: str
    alert_topic_arn: str
    metrics_namespace: str
    rate_limits: Mapping[RateAction, int]
    media_bucket: str
    shared: SharedSettings
    note_screening: NoteScreeningConfig


@dataclass(frozen=True)
class AnthropicIds:
    """The Workload Identity Federation IDs a Lambda exchanges its AWS token with (PLAN §9).

    The photo processor and the ``api`` Lambda each have their own federation rule, since a rule matches one
    exact role; the organization and service account are shared. They name the rule and accounts, and are
    not secrets.

    Parameters
    ----------
    federation_rule_id : str
        The federation rule (``fdrl_…``).
    organization_id : str
        The Claude organization (a UUID).
    service_account_id : str
        The service account (``svac_…``) the rule acts as.
    """

    federation_rule_id: str
    organization_id: str
    service_account_id: str


@dataclass(frozen=True)
class NoteScreeningConfig:
    """How the ``api`` Lambda screens notes (PLAN §7.5).

    Parameters
    ----------
    mode : NoteScreeningMode
        ``claude`` to screen each note, ``off`` to publish without a call.
    model : str
        Claude model used in ``claude`` mode.
    daily_cap : int
        Most Claude calls a day; later notes are held without a call.
    anthropic : AnthropicIds or None
        The ``api`` role's federation IDs in ``claude`` mode; None in ``off`` mode, which doesn't use them.
    """

    mode: NoteScreeningMode
    model: str
    daily_cap: int
    anthropic: AnthropicIds | None


@dataclass(frozen=True)
class ProcessorConfig:
    """Configuration for the ``photo-processor`` Lambda (PLAN §7.2).

    Parameters
    ----------
    stage : str
        Deployment stage, ``dev`` or ``prod``.
    table_name : str
        DynamoDB table name.
    media_bucket : str
        S3 bucket holding uploads, review copies and published photos.
    alert_topic_arn : str
        SNS topic for owner notices.
    metrics_namespace : str
        CloudWatch namespace of the custom metrics.
    screening_mode : ScreeningMode
        ``claude`` to screen with Claude, ``manual`` to send every photo to the owner.
    screening_model : str
        Claude model used in ``claude`` mode.
    daily_screening_cap : int
        Most Claude calls a day; later photos go to review without a call.
    anthropic : AnthropicIds or None
        Federation IDs in ``claude`` mode; None in ``manual`` mode, which doesn't use them.
    shared : SharedSettings
        The shared settings.
    """

    stage: str
    table_name: str
    media_bucket: str
    alert_topic_arn: str
    metrics_namespace: str
    screening_mode: ScreeningMode
    screening_model: str
    daily_screening_cap: int
    anthropic: AnthropicIds | None
    shared: SharedSettings


@dataclass(frozen=True)
class RefreshConfig:
    """Configuration for the ``geocode-refresh`` Lambda (PLAN §7.3).

    Parameters
    ----------
    stage : str
        Deployment stage, ``dev`` or ``prod``.
    table_name : str
        DynamoDB table name.
    google_secret_id : str
        Secrets Manager ID of the Google keys.
    alert_topic_arn : str
        SNS topic for owner alerts.
    metrics_namespace : str
        CloudWatch namespace of the custom metrics.
    max_coord_age_days : int
        Coordinates older than this are looked up again; below Google's 30-day limit.
    max_lookups_per_run : int
        Most Google lookups in one run, so a backlog can't use up the daily cap visitors share.
    shared : SharedSettings
        The shared settings.
    """

    stage: str
    table_name: str
    google_secret_id: str
    alert_topic_arn: str
    metrics_namespace: str
    max_coord_age_days: int
    max_lookups_per_run: int
    shared: SharedSettings


@dataclass(frozen=True)
class DashboardConfig:
    """Configuration for the ``dashboard-widget`` Lambda (PLAN §11).

    Parameters
    ----------
    stage : str
        Deployment stage, ``dev`` or ``prod``.
    region : str
        AWS region of the stack, for links to the console (``AWS_REGION``, which Lambda sets).
    table_name : str
        DynamoDB table name.
    media_bucket : str
        S3 bucket holding review copies and published photos.
    site_url : str
        The site's origin, ``https://`` and a host only, for links to photos and to displays on the map.
    shared : SharedSettings
        The shared settings.
    """

    stage: str
    region: str
    table_name: str
    media_bucket: str
    site_url: str
    shared: SharedSettings


def _settings_path() -> Path:
    """Return the packaged settings file if present, else the repository copy."""
    if _PACKAGED_SETTINGS.is_file():
        return _PACKAGED_SETTINGS
    return _REPO_SETTINGS


def _section(data: Mapping[str, object], key: str) -> Mapping[str, object]:
    """Return a nested object from parsed JSON, or raise ConfigError."""
    value = data.get(key)
    if not isinstance(value, dict):
        raise ConfigError(f"settings: '{key}' must be an object")
    return value


def _int(data: Mapping[str, object], key: str) -> int:
    """Return an integer setting, or raise ConfigError."""
    value = data.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ConfigError(f"settings: '{key}' must be an integer")
    return value


def _float(data: Mapping[str, object], key: str) -> float:
    """Return a numeric setting as float, or raise ConfigError."""
    value = data.get(key)
    if not isinstance(value, int | float) or isinstance(value, bool):
        raise ConfigError(f"settings: '{key}' must be a number")
    return float(value)


def _str(data: Mapping[str, object], key: str) -> str:
    """Return a non-empty string setting, or raise ConfigError."""
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise ConfigError(f"settings: '{key}' must be a non-empty string")
    return value


def load_shared_settings(path: Path | None = None) -> SharedSettings:
    """Load and check the shared settings file.

    Parameters
    ----------
    path : Path or None, optional
        File to read. Defaults to the packaged copy, or ``shared/settings.json`` in the repository.

    Returns
    -------
    SharedSettings
        The parsed settings.

    Raises
    ------
    ConfigError
        If the file is missing a value or a value has the wrong type.
    """
    source = path or _settings_path()
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"cannot read settings file {source}") from exc
    if not isinstance(data, dict):
        raise ConfigError("settings: top level must be an object")

    region = _section(data, "region")
    bounds = _section(region, "bounds")
    season = _section(data, "season")
    limits = _section(data, "limits")
    reasons = _section(data, "reports").get("reasons")
    if not isinstance(reasons, list) or not all(isinstance(r, str) and r for r in reasons):
        raise ConfigError("settings: 'reports.reasons' must be a list of strings")

    return SharedSettings(
        region=RegionSettings(
            name=_str(region, "name"),
            bounds=Bounds(
                south=_float(bounds, "south"),
                west=_float(bounds, "west"),
                north=_float(bounds, "north"),
                east=_float(bounds, "east"),
            ),
            region_code=_str(region, "regionCode"),
            geocode_components=_str(region, "geocodeComponents"),
        ),
        season=SeasonSettings(
            timezone=_str(season, "timezone"),
            start_month=_int(season, "startMonth"),
            first_season=_int(season, "firstSeason"),
        ),
        limits=Limits(
            note_max_chars=_int(limits, "noteMaxChars"),
            notes_per_display=_int(limits, "notesPerDisplay"),
            report_details_max_chars=_int(limits, "reportDetailsMaxChars"),
            address_max_chars=_int(limits, "addressMaxChars"),
            summary_max_chars=_int(limits, "summaryMaxChars"),
            geocode_max_candidates=_int(limits, "geocodeMaxCandidates"),
            request_body_max_bytes=_int(limits, "requestBodyMaxBytes"),
            nearby_duplicate_meters=_int(limits, "nearbyDuplicateMeters"),
            photo_content_type=_str(limits, "photoContentType"),
            photo_min_bytes=_int(limits, "photoMinBytes"),
            photo_max_bytes=_int(limits, "photoMaxBytes"),
            photo_max_edge_px=_int(limits, "photoMaxEdgePx"),
            photos_per_request=_int(limits, "photosPerRequest"),
            approved_photos_per_display=_int(limits, "approvedPhotosPerDisplay"),
        ),
        report_reasons=tuple(reasons),
    )


def _env(environ: Mapping[str, str], name: str) -> str:
    """Return a required environment variable, or raise ConfigError."""
    value = environ.get(name, "").strip()
    if not value:
        raise ConfigError(f"environment variable {name} is not set")
    return value


def _env_positive_int(environ: Mapping[str, str], name: str) -> int:
    """Return a required positive-integer environment variable, or raise ConfigError."""
    message = f"environment variable {name} must be a positive integer"
    try:
        number = int(_env(environ, name))
    except ValueError as exc:
        raise ConfigError(message) from exc
    if number <= 0:
        raise ConfigError(message)
    return number


def parse_rate_limits(raw: str) -> dict[RateAction, int]:
    """Parse the ``RATE_LIMITS`` JSON object into per-action hourly limits.

    Parameters
    ----------
    raw : str
        JSON such as ``{"geocode": 30, "displays": 10, "notes": 20, "reports": 10}``.

    Returns
    -------
    dict of RateAction to int
        A positive limit for every action.

    Raises
    ------
    ConfigError
        If the JSON is invalid, an action is missing or unknown, or a limit is not a positive integer.
    """
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError("RATE_LIMITS is not valid JSON") from exc
    if not isinstance(data, dict):
        raise ConfigError("RATE_LIMITS must be a JSON object")
    expected = {action.value for action in RateAction}
    if set(data) != expected:
        raise ConfigError(f"RATE_LIMITS must have exactly these keys: {sorted(expected)}")
    limits: dict[RateAction, int] = {}
    for key, value in data.items():
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise ConfigError(f"RATE_LIMITS['{key}'] must be a positive integer")
        limits[RateAction(key)] = value
    return limits


def load_api_config(environ: Mapping[str, str] | None = None) -> ApiConfig:
    """Build the ``api`` Lambda configuration from the environment and the shared settings.

    Parameters
    ----------
    environ : Mapping of str to str or None, optional
        Environment to read; defaults to ``os.environ``.

    Returns
    -------
    ApiConfig
        The configuration.

    Raises
    ------
    ConfigError
        If a required variable is missing or invalid.
    """
    env = os.environ if environ is None else environ
    note_mode = _env_mode(env, "NOTE_SCREENING_MODE", NoteScreeningMode)
    return ApiConfig(
        stage=_env(env, "STAGE"),
        app_version=_env(env, "APP_VERSION"),
        table_name=_env(env, "TABLE_NAME"),
        google_secret_id=_env(env, "GOOGLE_SECRET_ID"),
        app_secret_id=_env(env, "APP_SECRET_ID"),
        alert_topic_arn=_env(env, "ALERT_TOPIC_ARN"),
        metrics_namespace=_env(env, "METRICS_NAMESPACE"),
        rate_limits=parse_rate_limits(_env(env, "RATE_LIMITS")),
        media_bucket=_env(env, "MEDIA_BUCKET"),
        shared=load_shared_settings(),
        note_screening=NoteScreeningConfig(
            mode=note_mode,
            model=_env(env, "SCREENING_MODEL"),
            daily_cap=_env_positive_int(env, "DAILY_NOTE_SCREENING_CAP"),
            anthropic=_anthropic_ids(
                env, f"NOTE_SCREENING_MODE={note_mode}", calls_claude=note_mode is NoteScreeningMode.CLAUDE
            ),
        ),
    )


def load_refresh_config(environ: Mapping[str, str] | None = None) -> RefreshConfig:
    """Build the ``geocode-refresh`` Lambda configuration from the environment and the shared settings.

    Parameters
    ----------
    environ : Mapping of str to str or None, optional
        Environment to read; defaults to ``os.environ``.

    Returns
    -------
    RefreshConfig
        The configuration.

    Raises
    ------
    ConfigError
        If a required variable is missing or invalid.
    """
    env = os.environ if environ is None else environ
    return RefreshConfig(
        stage=_env(env, "STAGE"),
        table_name=_env(env, "TABLE_NAME"),
        google_secret_id=_env(env, "GOOGLE_SECRET_ID"),
        alert_topic_arn=_env(env, "ALERT_TOPIC_ARN"),
        metrics_namespace=_env(env, "METRICS_NAMESPACE"),
        max_coord_age_days=_env_positive_int(env, "MAX_COORD_AGE_DAYS"),
        max_lookups_per_run=_env_positive_int(env, "MAX_LOOKUPS_PER_RUN"),
        shared=load_shared_settings(),
    )


def _env_mode[M: StrEnum](environ: Mapping[str, str], name: str, modes: type[M]) -> M:
    """Return a required mode variable as one of its enum's values, or raise ConfigError."""
    try:
        return modes(_env(environ, name))
    except ValueError as exc:
        allowed = ", ".join(choice.value for choice in modes)
        raise ConfigError(f"environment variable {name} must be one of: {allowed}") from exc


def _anthropic_ids(env: Mapping[str, str], mode_setting: str, *, calls_claude: bool) -> AnthropicIds | None:
    """Read the federation IDs: all three in a mode that calls Claude; none are used otherwise."""
    if not calls_claude:
        # Ignored, set or not: a stage runs notes off until its api rule exists, while the shared IDs are set.
        return None
    names = ("ANTHROPIC_FEDERATION_RULE_ID", "ANTHROPIC_ORGANIZATION_ID", "ANTHROPIC_SERVICE_ACCOUNT_ID")
    values = [env.get(name, "").strip() for name in names]
    if all(values):
        return AnthropicIds(*values)
    missing = [name for name, value in zip(names, values, strict=True) if not value]
    raise ConfigError(f"{mode_setting} needs every Anthropic ID; missing: {', '.join(missing)}")


def load_processor_config(environ: Mapping[str, str] | None = None) -> ProcessorConfig:
    """Build the ``photo-processor`` Lambda configuration from the environment and the shared settings.

    Parameters
    ----------
    environ : Mapping of str to str or None, optional
        Environment to read; defaults to ``os.environ``.

    Returns
    -------
    ProcessorConfig
        The configuration.

    Raises
    ------
    ConfigError
        If a required variable is missing or invalid, or ``claude`` mode lacks a federation ID.
    """
    env = os.environ if environ is None else environ
    mode = _env_mode(env, "SCREENING_MODE", ScreeningMode)
    return ProcessorConfig(
        stage=_env(env, "STAGE"),
        table_name=_env(env, "TABLE_NAME"),
        media_bucket=_env(env, "MEDIA_BUCKET"),
        alert_topic_arn=_env(env, "ALERT_TOPIC_ARN"),
        metrics_namespace=_env(env, "METRICS_NAMESPACE"),
        screening_mode=mode,
        screening_model=_env(env, "SCREENING_MODEL"),
        daily_screening_cap=_env_positive_int(env, "DAILY_SCREENING_CAP"),
        anthropic=_anthropic_ids(env, f"SCREENING_MODE={mode}", calls_claude=mode is ScreeningMode.CLAUDE),
        shared=load_shared_settings(),
    )


def _site_origin(environ: Mapping[str, str], name: str) -> str:
    """Return a required ``https://host`` origin from the environment, or raise ConfigError."""
    value = _env(environ, name)
    parts = urlsplit(value)
    if parts.scheme != HTTPS_SCHEME or not parts.netloc or parts.path or parts.query or parts.fragment:
        raise ConfigError(f"environment variable {name} must be an https:// origin with no path")
    return value


def load_dashboard_config(environ: Mapping[str, str] | None = None) -> DashboardConfig:
    """Build the ``dashboard-widget`` Lambda configuration from the environment and the shared settings.

    Parameters
    ----------
    environ : Mapping of str to str or None, optional
        Environment to read; defaults to ``os.environ``.

    Returns
    -------
    DashboardConfig
        The configuration.

    Raises
    ------
    ConfigError
        If a required variable is missing, or ``SITE_URL`` is not an ``https://`` origin.
    """
    env = os.environ if environ is None else environ
    return DashboardConfig(
        stage=_env(env, "STAGE"),
        region=_env(env, "AWS_REGION"),
        table_name=_env(env, "TABLE_NAME"),
        media_bucket=_env(env, "MEDIA_BUCKET"),
        site_url=_site_origin(env, "SITE_URL"),
        shared=load_shared_settings(),
    )
