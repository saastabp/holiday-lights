"""The photo processor (PLAN §7.2): check, re-encode and screen each upload, then publish, reject or hold it.

Every change to a photo item is conditional on it still being ``pending``, so a duplicate S3 event, or two
copies of one running at once, count the photo once.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import timedelta
from enum import StrEnum
from urllib.parse import unquote_plus

from botocore.exceptions import BotoCoreError, ClientError

from holiday_lights.config import ScreeningMode
from holiday_lights.context import ProcessorContext
from holiday_lights.images import ImageRejectedError, ProcessedPhoto, process_photo
from holiday_lights.media import (
    ObjectMissingError,
    ObjectTooLargeError,
    PhotoKeys,
    UploadKey,
    parse_upload_key,
    photo_keys,
)
from holiday_lights.obs import Metric, logged_request
from holiday_lights.photo_publish import publish_photo
from holiday_lights.screening import Basis, Decision, ScreeningResult, daily_cap_result
from holiday_lights.store import (
    REJECTED_PHOTO_KEEP_DAYS,
    SCREENING_CAP_PK,
    ApproveOutcome,
    Photo,
    PhotoStatus,
    Screening,
)

logger = logging.getLogger(__name__)

OPERATION = "photo-processor"
CORRELATION_PREFIX = "photo:"
S3_EVENT_SOURCE = "aws:s3"
# A day's screening counter outlives its day a little, then TTL removes it.
CAP_COUNTER_KEEP_DAYS = 2
NOTICE_SUBJECT = "Holiday Lights ({stage}): {what}"
# Logged for Claude's three readings when there was no valid answer (manual mode, the daily cap, a failure).
NO_FLAG = "-"
REASONS_SEPARATOR = "; "


class Outcome(StrEnum):
    """What happened to one S3 event record."""

    APPROVED = "approved"
    REJECTED = "rejected"
    REVIEW = "review"
    # The photo was already dealt with (a duplicate event), or its item is gone.
    SKIPPED = "skipped"
    # Not an upload key this app issues, or another bucket.
    IGNORED = "ignored"


def _event_keys(event: Mapping[str, object], bucket: str) -> list[str | None]:
    """Return each record's URL-decoded key, or None for a record that isn't an object in the bucket."""
    records = event.get("Records")
    if not isinstance(records, list):
        raise ValueError("the event has no Records list")
    keys: list[str | None] = []
    for record in records:
        s3 = record.get("s3") if isinstance(record, dict) else None
        bucket_name = s3.get("bucket", {}).get("name") if isinstance(s3, dict) else None
        key = s3.get("object", {}).get("key") if isinstance(s3, dict) else None
        valid = (
            isinstance(record, dict)
            and record.get("eventSource") == S3_EVENT_SOURCE
            and bucket_name == bucket
            and isinstance(key, str)
        )
        # S3 event keys are URL-encoded, with "+" for spaces.
        keys.append(unquote_plus(key) if valid and isinstance(key, str) else None)
    return keys


def _notify(ctx: ProcessorContext, what: str, message: str) -> None:
    """Send an owner notice; a failure is logged, never fatal to the photo."""
    try:
        ctx.alerts.publish(NOTICE_SUBJECT.format(stage=ctx.config.stage, what=what), message)
    except (BotoCoreError, ClientError):
        logger.exception("sns.publish_failed what=%s", what)


def _review_command(ctx: ProcessorContext, season: int) -> str:
    """Return the CLI command that lists the photos waiting for review."""
    return f"scripts/moderate --stage {ctx.config.stage} --season {season} photos"


def _screen(ctx: ProcessorContext, season: int, jpeg: bytes) -> ScreeningResult:
    """Screen a photo, respecting the daily cap on Claude calls."""
    config = ctx.config
    if config.screening_mode is ScreeningMode.CLAUDE:
        now = ctx.clock()
        expires = int((now + timedelta(days=CAP_COUNTER_KEEP_DAYS)).timestamp())
        count = ctx.store.increment_counter(SCREENING_CAP_PK, ctx.local_day(now), expires)
        if count > config.daily_screening_cap:
            logger.warning("screening.capped count=%d cap=%d", count, config.daily_screening_cap)
            if count == config.daily_screening_cap + 1:
                _notify(
                    ctx,
                    "daily photo screening cap reached",
                    f"{config.daily_screening_cap} photos were screened today, the daily cap. Until midnight "
                    "Hawaii time, new photos go to review without a Claude call.\n\n"
                    f"List them with: {_review_command(ctx, season)}",
                )
            return daily_cap_result(config.screening_model)
    return ctx.screener.screen(jpeg)


def _reject(
    ctx: ProcessorContext, season: int, photo: Photo, keys: PhotoKeys, screening: Screening
) -> Outcome:
    """Mark a photo rejected (kept 30 days for the record) and delete its upload."""
    expires = int((ctx.clock() + timedelta(days=REJECTED_PHOTO_KEEP_DAYS)).timestamp())
    closed = ctx.store.close_photo(
        season,
        photo,
        from_status=PhotoStatus.PENDING,
        to_status=PhotoStatus.REJECTED,
        caption=None,
        screening=screening,
        expires_at=expires,
    )
    if not closed:
        return Outcome.SKIPPED
    ctx.metrics.count(Metric.PHOTOS_REJECTED)
    ctx.media.delete(keys.upload)
    return Outcome.REJECTED


def _hold_for_review(
    ctx: ProcessorContext, season: int, photo: Photo, keys: PhotoKeys, result: ScreeningResult
) -> Outcome:
    """Copy the upload to ``review/`` and mark the photo for the owner, notifying when Claude held it back."""
    ctx.media.copy(keys.upload, keys.review)
    closed = ctx.store.close_photo(
        season,
        photo,
        from_status=PhotoStatus.PENDING,
        to_status=PhotoStatus.REVIEW,
        caption=result.caption,
        screening=result.record(),
        expires_at=None,
    )
    if not closed:
        # Another run dealt with it; the review copy (same key either way) expires on its own.
        return Outcome.SKIPPED
    ctx.metrics.count(Metric.PHOTOS_REVIEW)
    if result.notify_owner:
        _notify(
            ctx,
            "photo needs review",
            f"Claude held back photo {photo.photo_id} of display {photo.place_id} (season {season}).\n"
            f"Reasons: {'; '.join(result.reasons) or 'none given'}\n\n"
            f"Look at it with: {_review_command(ctx, season)}",
        )
    ctx.media.delete(keys.upload)
    return Outcome.REVIEW


def _approve(
    ctx: ProcessorContext,
    season: int,
    photo: Photo,
    keys: PhotoKeys,
    processed: ProcessedPhoto,
    result: ScreeningResult,
) -> Outcome:
    """Publish an approved photo; a full (or deleted) display turns it into a rejection."""
    outcome = publish_photo(
        ctx.store,
        ctx.media,
        season,
        photo,
        processed,
        from_status=PhotoStatus.PENDING,
        caption=result.caption,
        screening=result.record(),
        max_photos=ctx.config.shared.limits.approved_photos_per_display,
    )
    if outcome is ApproveOutcome.APPROVED:
        ctx.metrics.count(Metric.PHOTOS_APPROVED)
        ctx.media.delete(keys.upload)
        return Outcome.APPROVED
    if outcome is ApproveOutcome.NOT_IN_STATE:
        return Outcome.SKIPPED
    reason = "the display already has the most photos it can hold"
    if outcome is ApproveOutcome.DISPLAY_MISSING:
        reason = "the display was deleted"
    record = Screening(result.mode, result.model, Decision.REJECT, (*result.reasons, reason))
    return _reject(ctx, season, photo, keys, record)


def _result_details(result: ScreeningResult) -> dict[str, str]:
    """Return a result's free text as extra log attributes, which Lambda's JSON log format writes as keys.

    Reasons and the thinking summary can hold any text, so they go in keys of their own rather than in the
    ``key=value`` message; the dashboard reads them from there (PLAN §11).
    """
    details = {"reasons": REASONS_SEPARATOR.join(result.reasons)}
    if result.thinking is not None:
        details["thinking"] = result.thinking
    return details


def _screen_and_act(ctx: ProcessorContext, season: int, photo: Photo, keys: PhotoKeys) -> Outcome:
    """Read, check and re-encode the upload, screen it, and act on the decision."""
    limits = ctx.config.shared.limits
    mode = ctx.config.screening_mode
    try:
        data = ctx.media.read(keys.upload, limits.photo_max_bytes)
        processed = process_photo(data, limits.photo_max_bytes, limits.photo_max_edge_px)
    except ObjectMissingError:
        # A copy of this event running alongside finished first: each outcome moves the item off pending
        # before it deletes the upload.
        logger.info("photo.upload_gone photo_id=%s", photo.photo_id)
        return Outcome.SKIPPED
    except (ObjectTooLargeError, ImageRejectedError) as exc:
        logger.info("photo.invalid photo_id=%s reason=%s", photo.photo_id, exc)
        return _reject(ctx, season, photo, keys, Screening(mode, None, Decision.REJECT, (str(exc),)))
    result = _screen(ctx, season, processed.screening)
    flags = result.flags
    readings: tuple[object, ...] = (NO_FLAG,) * 3
    if flags is not None:
        readings = (flags.holiday_display, flags.usable, flags.people_prominent)
    logger.info(
        "screening.result photo_id=%s mode=%s model=%s decision=%s basis=%s holiday_display=%s usable=%s "
        "people_prominent=%s",
        photo.photo_id,
        result.mode,
        result.model,
        result.decision,
        result.basis,
        *readings,
        extra=_result_details(result),
    )
    if result.basis is Basis.FAILED:
        ctx.metrics.count(Metric.SCREENING_ERRORS)
    if result.decision is Decision.APPROVE:
        return _approve(ctx, season, photo, keys, processed, result)
    if result.decision is Decision.REJECT:
        return _reject(ctx, season, photo, keys, result.record())
    return _hold_for_review(ctx, season, photo, keys, result)


def _process(ctx: ProcessorContext, upload: UploadKey) -> Outcome:
    """Process one upload whose key is valid."""
    keys = photo_keys(upload.season, upload.place_id, upload.photo_id)
    photo = ctx.store.get_photo(upload.season, upload.place_id, upload.photo_id)
    if photo is None:
        # Never issued, or its pending item already expired: nothing will ever show it.
        logger.warning("photo.orphan_upload key=%s", keys.upload)
        ctx.media.delete(keys.upload)
        return Outcome.SKIPPED
    if photo.status is not PhotoStatus.PENDING:
        logger.info("photo.already_handled photo_id=%s status=%s", photo.photo_id, photo.status)
        return Outcome.SKIPPED
    ctx.metrics.count(Metric.PHOTOS_UPLOADED)
    try:
        return _screen_and_act(ctx, upload.season, photo, keys)
    except Exception:  # noqa: BLE001 -- the photo's boundary: any error sends it to the owner (PLAN §7.2)
        logger.exception("photo.failed photo_id=%s; holding it for review", photo.photo_id)
        ctx.metrics.count(Metric.SCREENING_ERRORS)
        failed = ScreeningResult(
            Decision.REVIEW,
            Basis.FAILED,
            ("processing failed",),
            None,
            ctx.config.screening_mode,
            None,
        )
        # If this fails too, the error reaches Lambda: it retries, and the processor-errors alarm fires.
        return _hold_for_review(ctx, upload.season, photo, keys, failed)


def handle_event(ctx: ProcessorContext, event: Mapping[str, object]) -> dict[str, int]:
    """Process every record of an S3 ``ObjectCreated`` event.

    Parameters
    ----------
    ctx : ProcessorContext
        Processor context.
    event : Mapping of str to object
        The S3 notification event.

    Returns
    -------
    dict of str to int
        How many records ended in each outcome.

    Raises
    ------
    ValueError
        If the event is not an S3 notification.
    Exception
        Whatever stopped a photo from even reaching review; Lambda retries the event, and the
        processor-errors alarm reports it.
    """
    counts = {outcome.value: 0 for outcome in Outcome}
    for key in _event_keys(event, ctx.config.media_bucket):
        upload = parse_upload_key(key) if key is not None else None
        if upload is None:
            logger.warning("photo.ignored reason=not_an_upload_key")
            counts[Outcome.IGNORED] += 1
            continue
        correlation_id = f"{CORRELATION_PREFIX}{upload.photo_id}"
        with logged_request(
            logger,
            OPERATION,
            correlation_id,
            season=upload.season,
            place_id=upload.place_id,
            photo_id=upload.photo_id,
        ) as result:
            try:
                outcome = _process(ctx, upload)
            except Exception:
                result.status = "failed"
                logger.exception("photo.unprocessed photo_id=%s", upload.photo_id)
                raise
            result.status = outcome
        counts[outcome] += 1
    return counts
