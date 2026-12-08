"""Runtime configuration: the shared settings file plus the Lambda environment, as frozen dataclasses."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from holiday_lights.geo import Bounds
from holiday_lights.rate_limit import RateAction

# In the Lambda package, scripts/package copies shared/settings.json next to this module.
_PACKAGED_SETTINGS = Path(__file__).with_name("settings.json")
# In the repository (tests, local runs), the single source of truth.
_REPO_SETTINGS = Path(__file__).resolve().parents[2] / "shared" / "settings.json"


class ConfigError(Exception):
    """The settings file or the environment is missing a value or holds an invalid one."""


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
    """

    note_max_chars: int
    notes_per_display: int
    report_details_max_chars: int
    address_max_chars: int
    summary_max_chars: int
    geocode_max_candidates: int
    request_body_max_bytes: int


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
    rate_limits : Mapping of RateAction to int
        Hourly request limit per client for each action.
    shared : SharedSettings
        The shared settings.
    """

    stage: str
    app_version: str
    table_name: str
    google_secret_id: str
    app_secret_id: str
    alert_topic_arn: str
    rate_limits: Mapping[RateAction, int]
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
        ),
        report_reasons=tuple(reasons),
    )


def _env(environ: Mapping[str, str], name: str) -> str:
    """Return a required environment variable, or raise ConfigError."""
    value = environ.get(name, "").strip()
    if not value:
        raise ConfigError(f"environment variable {name} is not set")
    return value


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
    return ApiConfig(
        stage=_env(env, "STAGE"),
        app_version=_env(env, "APP_VERSION"),
        table_name=_env(env, "TABLE_NAME"),
        google_secret_id=_env(env, "GOOGLE_SECRET_ID"),
        app_secret_id=_env(env, "APP_SECRET_ID"),
        alert_topic_arn=_env(env, "ALERT_TOPIC_ARN"),
        rate_limits=parse_rate_limits(_env(env, "RATE_LIMITS")),
        shared=load_shared_settings(),
    )
