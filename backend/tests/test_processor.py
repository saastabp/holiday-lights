"""The photo processor end to end against moto: states, files, notices, metrics, duplicates and the cap."""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any

import boto3
import pytest

from holiday_lights.alerts import Alerts
from holiday_lights.config import ProcessorConfig, ScreeningMode, SharedSettings
from holiday_lights.context import ProcessorContext
from holiday_lights.media import MediaBucket, photo_keys
from holiday_lights.obs import Metrics
from holiday_lights.processor import Outcome, handle_event
from holiday_lights.screening import ManualScreener, Screener, ScreeningFlags, ScreeningResult
from holiday_lights.screening_outcomes import Basis, Decision
from holiday_lights.store import (
    SCREENING_CAP_PK,
    Coordinates,
    Display,
    Photo,
    PhotoStatus,
    Store,
    Visibility,
    display_sk,
    season_pk,
)
from tests.conftest import (
    MEDIA_BUCKET,
    METRICS_NAMESPACE,
    PLACE_ID,
    REGION,
    TABLE,
    Clock,
    metric_counts,
    object_keys,
)
from tests.images import COMMENT, jpeg, opened, png

SEASON = 2026
CLIENT = "0123456789abcdef0123456789abcdef"
MODEL = "claude-haiku-5-5"
CAPTION = "Rooftop reindeer and a lit palm tree"
CAP = 3


def claude(decision: Decision, basis: Basis = Basis.MODEL, caption: str | None = CAPTION) -> ScreeningResult:
    return ScreeningResult(decision, basis, (f"said {decision}",), caption, ScreeningMode.CLAUDE, MODEL)


@dataclass
class FakeScreener:
    result: ScreeningResult | Exception = field(default_factory=lambda: claude(Decision.APPROVE))
    calls: int = 0
    # Runs inside screen(), before the result is returned (to start a second run mid-way).
    during: Callable[[], None] | None = None

    def screen(self, jpeg_bytes: bytes) -> ScreeningResult:
        self.calls += 1
        assert opened(jpeg_bytes).format == "JPEG"
        if self.during is not None:
            during, self.during = self.during, None
            during()
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


@pytest.fixture
def screener() -> FakeScreener:
    return FakeScreener()


def processor_ctx(
    store: Store,
    media: MediaBucket,
    screener: Screener,
    topic_arn: str,
    clock: Clock,
    shared: SharedSettings,
    metric_lines: list[str],
    mode: ScreeningMode = ScreeningMode.CLAUDE,
) -> ProcessorContext:
    config = ProcessorConfig(
        stage="test",
        table_name=TABLE,
        media_bucket=MEDIA_BUCKET,
        alert_topic_arn=topic_arn,
        metrics_namespace=METRICS_NAMESPACE,
        screening_mode=mode,
        screening_model=MODEL,
        daily_screening_cap=CAP,
        anthropic=None,
        shared=shared,
    )
    return ProcessorContext(
        config=config,
        store=store,
        media=media,
        screener=screener,
        alerts=Alerts(boto3.client("sns", region_name=REGION), topic_arn),
        metrics=Metrics(METRICS_NAMESPACE, "test", write=metric_lines.append),
        clock=clock,
    )


@pytest.fixture
def pctx(store, media, screener, topic_arn, clock, shared, metric_lines) -> ProcessorContext:
    return processor_ctx(store, media, screener, topic_arn, clock, shared, metric_lines)


def add_display(store: Store, clock: Clock, photo_count: int = 0) -> None:
    coords = Coordinates(22.07, -159.32, clock.now)
    display = Display(PLACE_ID, coords, Visibility.VISIBLE, 0, photo_count, clock.now, CLIENT)
    assert store.create_display(SEASON, display, None)


def upload(store: Store, clock: Clock, data: bytes | None = None) -> Photo:
    """Write a pending photo item and its uploaded file, as the route and the browser would."""
    photo_id = str(uuid.uuid4())
    keys = photo_keys(SEASON, PLACE_ID, photo_id)
    expires = int((clock.now + timedelta(days=1)).timestamp())
    photo = Photo(
        photo_id, PLACE_ID, PhotoStatus.PENDING, keys.full, keys.thumb, clock.now, CLIENT, expires_at=expires
    )
    store.add_pending_photos(SEASON, PLACE_ID, [photo], 12, clock.now)
    boto3.client("s3", region_name=REGION).put_object(
        Bucket=MEDIA_BUCKET, Key=keys.upload, Body=jpeg(gps=True) if data is None else data
    )
    return photo


def s3_event(*keys: str, bucket: str = MEDIA_BUCKET) -> dict[str, Any]:
    return {
        "Records": [
            {"eventSource": "aws:s3", "s3": {"bucket": {"name": bucket}, "object": {"key": key, "size": 1}}}
            for key in keys
        ]
    }


def run(pctx: ProcessorContext, photo: Photo) -> dict[str, int]:
    return handle_event(pctx, s3_event(photo_keys(SEASON, PLACE_ID, photo.photo_id).upload))


def item(store: Store, photo: Photo) -> Photo:
    current = store.get_photo(SEASON, PLACE_ID, photo.photo_id)
    assert current is not None
    return current


def photo_count(store: Store) -> int:
    display = store.get_display(SEASON, PLACE_ID)
    assert display is not None
    return display.photo_count


@pytest.fixture
def display(store: Store, clock: Clock) -> None:
    add_display(store, clock)


def test_approval_publishes_clean_files_and_keeps_the_item(pctx, store, clock, display, metric_lines):
    photo = upload(store, clock)
    assert run(pctx, photo)[Outcome.APPROVED] == 1
    approved = item(store, photo)
    assert approved.status is PhotoStatus.APPROVED
    assert approved.expires_at is None
    assert approved.caption == CAPTION
    assert approved.screening is not None
    assert (approved.screening.mode, approved.screening.model) == ("claude", MODEL)
    assert photo_count(store) == 1
    keys = photo_keys(SEASON, PLACE_ID, photo.photo_id)
    assert object_keys() == sorted([keys.full, keys.thumb])
    published = boto3.client("s3", region_name=REGION).get_object(Bucket=MEDIA_BUCKET, Key=keys.full)
    assert published["ContentType"] == "image/jpeg"
    assert "immutable" in published["CacheControl"]
    body = published["Body"].read()
    assert not opened(body).getexif()
    assert COMMENT not in body
    assert metric_counts(metric_lines) == {"PhotosUploaded": 1, "PhotosApproved": 1}


def test_rejection_deletes_the_upload_and_expires_the_item(
    pctx, store, clock, display, screener, metric_lines
):
    screener.result = claude(Decision.REJECT)
    photo = upload(store, clock)
    assert run(pctx, photo)[Outcome.REJECTED] == 1
    rejected = item(store, photo)
    assert rejected.status is PhotoStatus.REJECTED
    assert rejected.expires_at == int((clock.now + timedelta(days=30)).timestamp())
    assert object_keys() == []
    assert photo_count(store) == 0
    assert metric_counts(metric_lines) == {"PhotosUploaded": 1, "PhotosRejected": 1}


def test_claude_review_copies_for_the_owner_and_sends_one_notice(
    pctx, store, clock, display, screener, alert_messages, metric_lines
):
    screener.result = claude(Decision.REVIEW)
    photo = upload(store, clock)
    assert run(pctx, photo)[Outcome.REVIEW] == 1
    held = item(store, photo)
    assert held.status is PhotoStatus.REVIEW
    assert held.expires_at is None
    assert held.caption == CAPTION
    assert object_keys() == [photo_keys(SEASON, PLACE_ID, photo.photo_id).review]
    (notice,) = alert_messages()
    assert photo.photo_id in notice
    assert "scripts/moderate --stage test --season 2026 photos" in notice
    assert metric_counts(metric_lines) == {"PhotosUploaded": 1, "PhotosReview": 1}


def test_manual_mode_sends_everything_to_review_without_notices(
    store, media, topic_arn, clock, shared, metric_lines, display, alert_messages
):
    ctx = processor_ctx(
        store, media, ManualScreener(), topic_arn, clock, shared, metric_lines, ScreeningMode.MANUAL
    )
    photo = upload(store, clock)
    assert run(ctx, photo)[Outcome.REVIEW] == 1
    assert item(store, photo).screening.mode == "manual"  # type: ignore[union-attr]
    assert alert_messages() == []
    # Manual mode makes no Claude calls, so it doesn't count against the cap.
    assert store.increment_counter(SCREENING_CAP_PK, "2026-12-09", 0) == 1


@pytest.mark.parametrize(
    "failure",
    [claude(Decision.REVIEW, Basis.FAILED, caption=None), RuntimeError("unexpected")],
)
def test_errors_go_to_review_counted_but_without_a_notice(
    pctx, store, clock, display, screener, alert_messages, metric_lines, failure, caplog
):
    screener.result = failure
    photo = upload(store, clock)
    assert run(pctx, photo)[Outcome.REVIEW] == 1
    assert item(store, photo).status is PhotoStatus.REVIEW
    assert alert_messages() == []
    assert metric_counts(metric_lines) == {"PhotosUploaded": 1, "ScreeningErrors": 1, "PhotosReview": 1}


@pytest.mark.parametrize("data", [png(), b"\xff\xd8\xff" + bytes(5000), jpeg(2100, 200)])
def test_files_that_are_not_acceptable_jpegs_are_rejected_without_a_call(
    pctx, store, clock, display, screener, data
):
    photo = upload(store, clock, data)
    assert run(pctx, photo)[Outcome.REJECTED] == 1
    assert screener.calls == 0
    assert item(store, photo).screening.decision == "reject"  # type: ignore[union-attr]
    assert object_keys() == []


def test_an_oversize_object_is_rejected_unread(pctx, store, clock, display, screener, shared):
    photo = upload(store, clock, b"\xff\xd8\xff" + bytes(shared.limits.photo_max_bytes))
    assert run(pctx, photo)[Outcome.REJECTED] == 1
    assert screener.calls == 0


def test_an_upload_already_gone_is_skipped_without_an_error(pctx, store, clock, display, screener):
    # What a copy of the event sees when another copy finished first and deleted the upload.
    photo = upload(store, clock)
    boto3.client("s3", region_name=REGION).delete_object(
        Bucket=MEDIA_BUCKET, Key=photo_keys(SEASON, PLACE_ID, photo.photo_id).upload
    )
    assert run(pctx, photo)[Outcome.SKIPPED] == 1
    assert screener.calls == 0
    assert object_keys() == []


def test_a_duplicate_event_changes_nothing(pctx, store, clock, display, screener, metric_lines):
    photo = upload(store, clock)
    run(pctx, photo)
    assert run(pctx, photo)[Outcome.SKIPPED] == 1
    assert screener.calls == 1
    assert photo_count(store) == 1
    assert metric_counts(metric_lines)["PhotosApproved"] == 1


def test_two_copies_of_one_event_at_once_count_the_photo_once(pctx, store, clock, display, screener):
    photo = upload(store, clock)
    outcomes: list[dict[str, int]] = []
    # The second copy runs while the first is screening: both read the photo as pending.
    screener.during = lambda: outcomes.append(run(pctx, photo))
    outcomes.append(run(pctx, photo))
    assert [o[Outcome.APPROVED] for o in outcomes] == [1, 0]
    assert outcomes[1][Outcome.SKIPPED] == 1
    assert photo_count(store) == 1
    keys = photo_keys(SEASON, PLACE_ID, photo.photo_id)
    # Both runs wrote the same keys; the published files stay.
    assert object_keys() == sorted([keys.full, keys.thumb])


def test_a_late_copy_that_disagrees_takes_its_files_down(pctx, store, clock, display, screener):
    photo = upload(store, clock)

    def reject_meanwhile() -> None:
        screener.result = claude(Decision.REJECT)
        run(pctx, photo)
        screener.result = claude(Decision.APPROVE)

    screener.during = reject_meanwhile
    assert run(pctx, photo)[Outcome.SKIPPED] == 1
    assert item(store, photo).status is PhotoStatus.REJECTED
    assert object_keys("photos/") == []


def test_an_approval_on_a_full_display_becomes_a_rejection(pctx, store, clock, screener, metric_lines):
    # The photo is accepted with room for one more; another photo takes that place before it is screened.
    add_display(store, clock, photo_count=11)
    photo = upload(store, clock)
    boto3.client("dynamodb", region_name=REGION).update_item(
        TableName=TABLE,
        Key={"PK": {"S": season_pk(SEASON)}, "SK": {"S": display_sk(PLACE_ID)}},
        UpdateExpression="SET photoCount = :twelve",
        ExpressionAttributeValues={":twelve": {"N": "12"}},
    )
    assert run(pctx, photo)[Outcome.REJECTED] == 1
    rejected = item(store, photo)
    assert rejected.status is PhotoStatus.REJECTED
    assert "most photos" in " ".join(rejected.screening.reasons)  # type: ignore[union-attr]
    assert object_keys() == []
    assert photo_count(store) == 12
    assert metric_counts(metric_lines) == {"PhotosUploaded": 1, "PhotosRejected": 1}


def test_over_the_daily_cap_photos_go_to_review_with_one_notice(
    pctx, store, clock, display, screener, alert_messages
):
    photos = [upload(store, clock) for _ in range(CAP + 2)]
    for photo in photos:
        run(pctx, photo)
    assert screener.calls == CAP
    statuses = [item(store, photo).status for photo in photos]
    assert statuses == [PhotoStatus.APPROVED] * CAP + [PhotoStatus.REVIEW] * 2
    assert item(store, photos[-1]).screening.reasons == ("daily screening cap reached",)  # type: ignore[union-attr]
    (notice,) = alert_messages()
    assert "daily cap" in notice
    # The next day starts a new count (the cap counts by the day on Kauaʻi).
    clock.now += timedelta(days=1)
    run(pctx, upload(store, clock))
    assert screener.calls == CAP + 1


def test_orphan_uploads_are_deleted_and_unknown_keys_ignored(pctx, store, clock, display, screener):
    orphan = photo_keys(SEASON, PLACE_ID, str(uuid.uuid4())).upload
    boto3.client("s3", region_name=REGION).put_object(Bucket=MEDIA_BUCKET, Key=orphan, Body=jpeg())
    counts = handle_event(pctx, s3_event(orphan, "uploads/2026/x/../y.jpg", "uploads/not-a-key.jpg"))
    assert counts[Outcome.SKIPPED] == 1
    assert counts[Outcome.IGNORED] == 2
    assert object_keys() == []
    assert handle_event(pctx, s3_event(orphan, bucket="another-bucket"))[Outcome.IGNORED] == 1
    assert screener.calls == 0
    with pytest.raises(ValueError, match="Records"):
        handle_event(pctx, {"detail": {}})


def test_entry_and_exit_logs_pair_with_the_photo_correlation_id(pctx, store, clock, display, caplog):
    caplog.set_level(logging.INFO)
    photo = upload(store, clock)
    run(pctx, photo)
    correlation = f"photo:{photo.photo_id}"
    start = [r.getMessage() for r in caplog.records if "request.start" in r.getMessage()]
    end = [r.getMessage() for r in caplog.records if "request.end" in r.getMessage()]
    assert len(start) == len(end) == 1
    assert correlation in start[0]
    assert f"place_id={PLACE_ID}" in start[0]
    assert correlation in end[0]
    assert re.search(r"status=approved duration_ms=\d+", end[0])


def result_record(caplog: pytest.LogCaptureFixture) -> logging.LogRecord:
    (record,) = [r for r in caplog.records if r.getMessage().startswith("screening.result ")]
    return record


def test_the_result_line_carries_claudes_readings_reasons_and_thinking(
    pctx, store, clock, display, screener, caplog
):
    caplog.set_level(logging.INFO)
    flags = ScreeningFlags(holiday_display=True, usable=False, people_prominent=False)
    screener.result = replace(claude(Decision.REVIEW), flags=flags, thinking="The mesh blurs it.")
    run(pctx, upload(store, clock))
    record = result_record(caplog)
    assert "decision=review basis=model holiday_display=True usable=False people_prominent=False" in (
        record.getMessage()
    )
    # Free text goes in JSON keys of its own (Lambda's JSON log format writes extra attributes as keys).
    assert record.reasons == "said review"  # type: ignore[attr-defined]
    assert record.thinking == "The mesh blurs it."  # type: ignore[attr-defined]


def test_a_result_without_an_answer_logs_no_readings_and_no_thinking(
    store, media, topic_arn, clock, shared, metric_lines, display, caplog
):
    caplog.set_level(logging.INFO)
    ctx = processor_ctx(
        store, media, ManualScreener(), topic_arn, clock, shared, metric_lines, ScreeningMode.MANUAL
    )
    run(ctx, upload(store, clock))
    record = result_record(caplog)
    assert "holiday_display=- usable=- people_prominent=-" in record.getMessage()
    assert record.reasons == "manual screening mode"  # type: ignore[attr-defined]
    assert not hasattr(record, "thinking")


def test_a_failure_that_stops_even_the_review_reaches_lambda(pctx, store, clock, display, screener, caplog):
    caplog.set_level(logging.INFO)
    photo = upload(store, clock)
    screener.result = RuntimeError("screening broke")
    # The review copy can't be made either: the upload is gone by the time the fallback runs.
    screener.during = lambda: boto3.client("s3", region_name=REGION).delete_object(
        Bucket=MEDIA_BUCKET, Key=photo_keys(SEASON, PLACE_ID, photo.photo_id).upload
    )
    with pytest.raises(Exception, match="NoSuchKey|Not Found|does not exist"):
        run(pctx, photo)
    assert item(store, photo).status is PhotoStatus.PENDING
    assert "status=failed" in caplog.text
    assert any(record.levelno == logging.ERROR and record.exc_info for record in caplog.records)
