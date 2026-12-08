"""The geocode-refresh job: renew stored coordinates before Google's 30-day limit (PLAN §7.3, §8.3)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from botocore.exceptions import ClientError

from holiday_lights.context import RefreshContext
from holiday_lights.google_geocode import GeocodeUnavailableError, PlaceLookupError, PlaceRetiredError
from holiday_lights.obs import Metric, logged_request, resolve_correlation_id
from holiday_lights.season import season_for
from holiday_lights.store import Coordinates, Display

logger = logging.getLogger(__name__)

OPERATION = "geocode-refresh"
# Google's limit on keeping coordinates (PLAN §8.3).
GOOGLE_MAX_CACHE_DAYS = 30
# A display left over the per-run cap at this age could pass Google's limit before the run after next, so
# the run fails: the alarm leaves the owner a day to run the job again by hand (infra/README.md).
DEFERRED_ALARM_AGE_DAYS = GOOGLE_MAX_CACHE_DAYS - 2
# Stop calling Google after this many outages in a row; the displays left are tried in tomorrow's run.
MAX_CONSECUTIVE_OUTAGES = 3
# Stop starting lookups when less time than this is left, so the summary, metrics and email still go out.
STOP_MARGIN_SECONDS = 30.0
# Sorts displays without coordinates (never stale, so never expected here) first.
_NO_COORDS = datetime.min.replace(tzinfo=UTC)


class RefreshFailedError(Exception):
    """A run left stale displays unrefreshed, or left some over the cap too close to Google's limit."""


class Outcome(StrEnum):
    """What happened to one stale display."""

    REFRESHED = "refreshed"
    PLACE_ID_CHANGED = "place_id_changed"
    RETIRED = "retired"
    CHANGED_MEANWHILE = "changed_meanwhile"
    FAILED = "failed"
    UNAVAILABLE = "unavailable"


@dataclass
class RefreshSummary:
    """Counts for one run, and what the owner should be told.

    Parameters
    ----------
    stale : int
        Displays whose coordinates were older than the limit.
    deferred : int
        Stale displays over the per-run cap; the next run takes them first.
    deferred_at_risk : int
        Deferred displays at least ``DEFERRED_ALARM_AGE_DAYS`` old; any of these fails the run.
    refreshed : int
        Displays given new coordinates (``place_id_changed`` included).
    place_id_changed : int
        Refreshed displays for which Google returned a different place ID.
    retired : int
        Displays hidden because Google retired their place ID.
    skipped : int
        Displays changed, retired or deleted by something else during the run.
    failed : int
        Stale displays not refreshed for any other reason; any of these fails the run.
    notices : list of str
        Lines for the owner's email.
    """

    stale: int = 0
    deferred: int = 0
    deferred_at_risk: int = 0
    refreshed: int = 0
    place_id_changed: int = 0
    retired: int = 0
    skipped: int = 0
    failed: int = 0
    notices: list[str] = field(default_factory=list)

    @property
    def succeeded(self) -> bool:
        """Return whether every display the run took on was dealt with.

        Returns
        -------
        bool
            True when nothing failed and nothing left over the cap is close to Google's limit.
        """
        return self.failed == 0 and self.deferred_at_risk == 0

    def record(self, outcome: Outcome) -> None:
        """Count one display's outcome.

        Parameters
        ----------
        outcome : Outcome
            What happened to it.
        """
        if outcome in (Outcome.REFRESHED, Outcome.PLACE_ID_CHANGED):
            self.refreshed += 1
        if outcome is Outcome.PLACE_ID_CHANGED:
            self.place_id_changed += 1
        elif outcome is Outcome.RETIRED:
            self.retired += 1
        elif outcome is Outcome.CHANGED_MEANWHILE:
            self.skipped += 1
        elif outcome in (Outcome.FAILED, Outcome.UNAVAILABLE):
            self.failed += 1

    def counts(self) -> dict[str, int]:
        """Return the counts, for the log and the handler's result.

        Returns
        -------
        dict of str to int
            Every count by name.
        """
        return {
            "stale": self.stale,
            "deferred": self.deferred,
            "deferred_at_risk": self.deferred_at_risk,
            "refreshed": self.refreshed,
            "place_id_changed": self.place_id_changed,
            "retired": self.retired,
            "skipped": self.skipped,
            "failed": self.failed,
        }


def _fetched_at(display: Display) -> datetime:
    """Return when a display's coordinates were fetched, for sorting oldest first."""
    return display.coords.geocoded_at if display.coords is not None else _NO_COORDS


def _moderate_command(ctx: RefreshContext, season: int, command: str) -> str:
    """Return the owner CLI command line for one action."""
    return f"scripts/moderate --stage {ctx.config.stage} --season {season} {command}"


def _refresh_one(
    ctx: RefreshContext, season: int, display: Display, now: datetime, summary: RefreshSummary
) -> Outcome:
    """Look one stale display up again and store what Google says."""
    place_id = display.place_id
    if display.coords is None:
        return Outcome.CHANGED_MEANWHILE
    previous = display.coords.geocoded_at
    try:
        result = ctx.refresher.refresh_place(place_id)
    except PlaceRetiredError:
        if not ctx.store.retire_display(season, place_id, previous):
            return Outcome.CHANGED_MEANWHILE
        summary.notices.append(
            f"Season {season}: Google says place ID {place_id} no longer exists (NOT_FOUND). The display was "
            f"hidden and its coordinates removed. To delete it: "
            f"{_moderate_command(ctx, season, f'delete display {place_id}')}"
        )
        return Outcome.RETIRED
    except GeocodeUnavailableError:
        logger.exception("refresh.lookup_failed season=%d place_id=%s reason=unavailable", season, place_id)
        return Outcome.UNAVAILABLE
    except PlaceLookupError:
        logger.exception("refresh.lookup_failed season=%d place_id=%s reason=no_result", season, place_id)
        return Outcome.FAILED
    if not ctx.config.shared.region.bounds.contains(result.lat, result.lng):
        # Every stored location must be on Kauaʻi (§10.1). Hiding it could hide a real display over a Google
        # mistake, so nothing changes and the run fails until the owner decides.
        logger.error(
            "refresh.outside_region season=%d place_id=%s returned_place_id=%s",
            season,
            place_id,
            result.place_id,
        )
        summary.notices.append(
            f"Season {season}: Google now places display {place_id} outside Kauaʻi (place ID "
            f"{result.place_id}). Its coordinates were not changed, and the job fails daily until it's dealt "
            f"with. Check it with: {_moderate_command(ctx, season, f'show {place_id}')}"
        )
        return Outcome.FAILED
    coords = Coordinates(result.lat, result.lng, now)
    if not ctx.store.update_coordinates(season, place_id, coords, previous):
        return Outcome.CHANGED_MEANWHILE
    if result.place_id == place_id:
        return Outcome.REFRESHED
    logger.warning(
        "refresh.place_id_changed season=%d place_id=%s new_place_id=%s", season, place_id, result.place_id
    )
    summary.notices.append(
        f"Season {season}: Google now returns place ID {result.place_id} for display {place_id}. Its "
        f"coordinates were refreshed and it keeps its original ID. Check it with: "
        f"{_moderate_command(ctx, season, f'show {place_id}')}"
    )
    return Outcome.PLACE_ID_CHANGED


def _stop_reason(outages: int, seconds_left: float) -> str | None:
    """Return why the run should stop starting lookups, or None to carry on."""
    if outages >= MAX_CONSECUTIVE_OUTAGES:
        return "google_unavailable"
    if seconds_left < STOP_MARGIN_SECONDS:
        return "out_of_time"
    return None


def run_refresh(ctx: RefreshContext, seconds_left: Callable[[], float]) -> RefreshSummary:
    """Look up every stale display in every season, oldest first, up to the per-run cap.

    Parameters
    ----------
    ctx : RefreshContext
        Refresh context.
    seconds_left : Callable[[], float]
        Seconds before the Lambda times out.

    Returns
    -------
    RefreshSummary
        Counts and owner notices.

    Raises
    ------
    botocore.exceptions.ClientError
        If the stale displays cannot be read.
    holiday_lights.store.StoreDataError
        If a stored display is malformed.
    """
    now = ctx.clock()
    rule = ctx.config.shared.season
    current = season_for(now, rule.timezone, rule.start_month)
    fetched_before = now - timedelta(days=ctx.config.max_coord_age_days)
    stale = [
        (season, display)
        for season in range(rule.first_season, current + 1)
        for display in ctx.store.stale_displays(season, fetched_before)
    ]
    stale.sort(key=lambda pair: _fetched_at(pair[1]))
    batch = stale[: ctx.config.max_lookups_per_run]
    deferred = stale[len(batch) :]
    at_risk_before = now - timedelta(days=DEFERRED_ALARM_AGE_DAYS)
    summary = RefreshSummary(
        stale=len(stale),
        deferred=len(deferred),
        deferred_at_risk=sum(1 for _, display in deferred if _fetched_at(display) < at_risk_before),
    )
    if summary.deferred:
        logger.warning(
            "refresh.deferred count=%d at_risk=%d max_lookups_per_run=%d",
            summary.deferred,
            summary.deferred_at_risk,
            ctx.config.max_lookups_per_run,
        )
    if summary.deferred_at_risk:
        logger.error(
            "refresh.deferred_at_risk count=%d age_days=%d: run the job again by hand",
            summary.deferred_at_risk,
            DEFERRED_ALARM_AGE_DAYS,
        )
    outages = 0
    for index, (season, display) in enumerate(batch):
        reason = _stop_reason(outages, seconds_left())
        if reason is not None:
            not_tried = batch[index:]
            summary.failed += len(not_tried)
            logger.error(
                "refresh.stopped reason=%s not_tried=%d place_ids=%s",
                reason,
                len(not_tried),
                ",".join(f"{left_season}/{left.place_id}" for left_season, left in not_tried),
            )
            break
        try:
            outcome = _refresh_one(ctx, season, display, now, summary)
        except ClientError:
            logger.exception("refresh.store_failed season=%d place_id=%s", season, display.place_id)
            outcome = Outcome.FAILED
        outages = outages + 1 if outcome is Outcome.UNAVAILABLE else 0
        summary.record(outcome)
    return summary


def _report(ctx: RefreshContext, summary: RefreshSummary) -> None:
    """Log the counts, record the metrics and email the owner anything that needs a look."""
    logger.info(
        "refresh.summary %s", " ".join(f"{name}={value}" for name, value in summary.counts().items())
    )
    ctx.metrics.count(Metric.COORDS_REFRESHED, summary.refreshed)
    if summary.notices:
        ctx.alerts.publish(
            f"Holiday Lights ({ctx.config.stage}): coordinate refresh needs a look",
            "\n\n".join(summary.notices),
        )
    if summary.succeeded:
        ctx.metrics.count(Metric.REFRESH_SUCCEEDED)


def handle_refresh(ctx: RefreshContext, seconds_left: Callable[[], float]) -> dict[str, int]:
    """Run one refresh with paired entry and exit logs, and fail loudly if anything was left undone.

    Parameters
    ----------
    ctx : RefreshContext
        Refresh context.
    seconds_left : Callable[[], float]
        Seconds before the Lambda times out.

    Returns
    -------
    dict of str to int
        The run's counts.

    Raises
    ------
    RefreshFailedError
        If any stale display the run took on was not refreshed, or any left over the per-run cap is close to
        Google's limit, so the Lambda's error alarm fires and ``RefreshSucceeded`` is not recorded.
    Exception
        Anything else that stops the run, after it is logged.
    """
    run_id = resolve_correlation_id(None)
    with logged_request(logger, OPERATION, run_id, stage=ctx.config.stage) as outcome:
        try:
            summary = run_refresh(ctx, seconds_left)
            _report(ctx, summary)
            if not summary.succeeded:
                raise RefreshFailedError(
                    f"{summary.failed} stale displays were not refreshed; {summary.deferred_at_risk} left "
                    f"over the per-run cap are at least {DEFERRED_ALARM_AGE_DAYS} days old"
                )
        except Exception:
            outcome.status = "failed"
            logger.exception("refresh.failed run_id=%s", run_id)
            raise
        outcome.status = "ok"
        return summary.counts()
