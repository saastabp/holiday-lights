"""Shared fixtures: moto-backed AWS, a fake geocoder, a settable clock and event builders."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import boto3
import pytest
from moto import mock_aws

from holiday_lights.alerts import Alerts
from holiday_lights.config import (
    ApiConfig,
    NoteScreeningConfig,
    NoteScreeningMode,
    SharedSettings,
    load_shared_settings,
)
from holiday_lights.context import AppContext
from holiday_lights.google_geocode import GeocodeResult
from holiday_lights.media import S3_CLIENT_CONFIG, MediaBucket
from holiday_lights.note_screening import OffNoteScreener
from holiday_lights.obs import Metrics
from holiday_lights.rate_limit import RateAction, RateLimiter
from holiday_lights.secret_cache import SecretCache
from holiday_lights.store import Store

REGION = "us-west-2"
TABLE = "holiday-lights-test"
MEDIA_BUCKET = "holiday-lights-test-media"
GOOGLE_SECRET = "holiday-lights/test/google"
APP_SECRET = "holiday-lights/test/app"
# Sentinel secret values: tests assert they never appear in logs.
SERVER_KEY = "SENTINEL-SERVER-KEY-0001"
ORIGIN_VERIFY = "SENTINEL-ORIGIN-VERIFY-0002"
IP_SALT = "SENTINEL-IP-SALT-0003"
CLIENT_IP = "203.0.113.7"
PLACE_ID = "ChIJtestPlaceId0001"
OTHER_PLACE_ID = "ChIJtestPlaceId0002"
OAHU_PLACE_ID = "ChIJoahuPlaceId0001"
METRICS_NAMESPACE = "HolidayLightsTest"
SCREENING_MODEL = "claude-haiku-5-5"
NOTE_SCREENING_CAP = 1000
REPO_ROOT = Path(__file__).resolve().parents[2]


@dataclass
class Clock:
    """A settable clock."""

    now: datetime = field(default_factory=lambda: datetime(2026, 12, 10, 4, 0, tzinfo=UTC))

    def __call__(self) -> datetime:
        return self.now


@dataclass
class FakeGeocoder:
    """Returns canned results and records every call."""

    by_place: dict[str, list[GeocodeResult]] = field(default_factory=dict)
    by_text: dict[str, list[GeocodeResult]] = field(default_factory=dict)
    nearest: list[GeocodeResult] = field(default_factory=list)
    # For refresh_place: a result to return, or an exception to raise.
    refreshed: dict[str, GeocodeResult | Exception] = field(default_factory=dict)
    calls: list[tuple[str, object]] = field(default_factory=list)

    def by_place_id(self, place_id: str) -> list[GeocodeResult]:
        self.calls.append(("place_id", place_id))
        return self.by_place.get(place_id, [])

    def refresh_place(self, place_id: str) -> GeocodeResult:
        self.calls.append(("refresh", place_id))
        answer = self.refreshed[place_id]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def by_address(self, address: str) -> list[GeocodeResult]:
        self.calls.append(("address", address))
        return self.by_text.get(address, [])

    def by_location(self, lat: float, lng: float) -> list[GeocodeResult]:
        self.calls.append(("location", (lat, lng)))
        return self.nearest


def kauai_result(place_id: str = PLACE_ID, *, partial: bool = False) -> GeocodeResult:
    return GeocodeResult(place_id, "4-1234 Kuhio Hwy, Kapaʻa, HI 96746, USA", 22.07, -159.32, partial)


def oahu_result() -> GeocodeResult:
    return GeocodeResult(OAHU_PLACE_ID, "Honolulu, HI, USA", 21.30, -157.85, False)


@pytest.fixture
def shared() -> SharedSettings:
    return load_shared_settings()


@pytest.fixture
def aws(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name, value in {
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
        "AWS_SESSION_TOKEN": "testing",
        "AWS_DEFAULT_REGION": REGION,
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    with mock_aws():
        dynamodb = boto3.client("dynamodb", region_name=REGION)
        dynamodb.create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        secrets = boto3.client("secretsmanager", region_name=REGION)
        secrets.create_secret(
            Name=GOOGLE_SECRET,
            SecretString=json.dumps({"serverKey": SERVER_KEY, "browserKey": "b", "mapId": "m"}),
        )
        secrets.create_secret(
            Name=APP_SECRET, SecretString=json.dumps({"originVerify": ORIGIN_VERIFY, "ipHashSalt": IP_SALT})
        )
        boto3.client("s3", region_name=REGION).create_bucket(
            Bucket=MEDIA_BUCKET, CreateBucketConfiguration={"LocationConstraint": "us-west-2"}
        )
        yield


@pytest.fixture
def topic_arn(aws: None) -> str:
    return boto3.client("sns", region_name=REGION).create_topic(Name="alerts")["TopicArn"]


@pytest.fixture
def alert_messages(topic_arn: str) -> Callable[[], list[str]]:
    """Subscribe a queue to the alert topic; the returned function reads the message bodies sent so far."""
    sqs = boto3.client("sqs", region_name=REGION)
    queue_url = sqs.create_queue(QueueName="alerts")["QueueUrl"]
    attributes = sqs.get_queue_attributes(QueueUrl=queue_url, AttributeNames=["QueueArn"])["Attributes"]
    boto3.client("sns", region_name=REGION).subscribe(
        TopicArn=topic_arn, Protocol="sqs", Endpoint=attributes["QueueArn"]
    )

    def read() -> list[str]:
        messages = sqs.receive_message(QueueUrl=queue_url, MaxNumberOfMessages=10).get("Messages", [])
        return [json.loads(message["Body"])["Message"] for message in messages]

    return read


@pytest.fixture
def metric_lines() -> list[str]:
    """The EMF lines the context's metrics write."""
    return []


def metric_counts(lines: list[str]) -> dict[str, int]:
    """Sum the counts in EMF lines by metric name."""
    totals: dict[str, int] = {}
    for line in lines:
        record = json.loads(line)
        for metric in record["_aws"]["CloudWatchMetrics"][0]["Metrics"]:
            totals[metric["Name"]] = totals.get(metric["Name"], 0) + record[metric["Name"]]
    return totals


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def geocoder() -> FakeGeocoder:
    return FakeGeocoder()


@pytest.fixture
def store(aws: None) -> Store:
    return Store(boto3.client("dynamodb", region_name=REGION), TABLE)


@pytest.fixture
def media(aws: None) -> MediaBucket:
    return MediaBucket(boto3.client("s3", region_name=REGION, config=S3_CLIENT_CONFIG), MEDIA_BUCKET)


def object_keys(prefix: str = "") -> list[str]:
    """List the media bucket's keys under a prefix."""
    response = boto3.client("s3", region_name=REGION).list_objects_v2(Bucket=MEDIA_BUCKET, Prefix=prefix)
    return sorted(item["Key"] for item in response.get("Contents", []))


RATE_LIMITS = {
    RateAction.GEOCODE: 30,
    RateAction.DISPLAYS: 10,
    RateAction.NOTES: 20,
    RateAction.REPORTS: 10,
    RateAction.PHOTOS: 20,
}


@pytest.fixture
def ctx(
    aws: None,
    store: Store,
    topic_arn: str,
    clock: Clock,
    geocoder: FakeGeocoder,
    shared: SharedSettings,
    metric_lines: list[str],
    media: MediaBucket,
) -> AppContext:
    config = ApiConfig(
        stage="test",
        app_version="test-version",
        table_name=TABLE,
        google_secret_id=GOOGLE_SECRET,
        app_secret_id=APP_SECRET,
        alert_topic_arn=topic_arn,
        metrics_namespace=METRICS_NAMESPACE,
        rate_limits=RATE_LIMITS,
        media_bucket=MEDIA_BUCKET,
        shared=shared,
        note_screening=NoteScreeningConfig(NoteScreeningMode.OFF, SCREENING_MODEL, NOTE_SCREENING_CAP, None),
    )
    return AppContext(
        config=config,
        store=store,
        geocoder=geocoder,
        rate_limiter=RateLimiter(store, RATE_LIMITS, clock),
        alerts=Alerts(boto3.client("sns", region_name=REGION), topic_arn),
        secrets=SecretCache(boto3.client("secretsmanager", region_name=REGION)),
        metrics=Metrics(METRICS_NAMESPACE, "test", write=metric_lines.append),
        clock=clock,
        media=media,
        note_screener=OffNoteScreener(),
    )


def make_event(
    route_key: str,
    *,
    body: object = None,
    path: dict[str, str] | None = None,
    query: dict[str, str] | None = None,
    origin: str | None = ORIGIN_VERIFY,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Build an HTTP API payload 2.0 event as CloudFront would forward it."""
    all_headers = {"content-type": "application/json", "cloudfront-viewer-address": f"{CLIENT_IP}:443"}
    if origin is not None:
        all_headers["x-origin-verify"] = origin
    all_headers.update(headers or {})
    event: dict[str, Any] = {
        "version": "2.0",
        "routeKey": route_key,
        "headers": all_headers,
        "isBase64Encoded": False,
        "requestContext": {"http": {"sourceIp": "130.176.0.1"}},
    }
    if body is not None:
        event["body"] = body if isinstance(body, str) else json.dumps(body)
    if path:
        event["pathParameters"] = path
    if query:
        event["queryStringParameters"] = query
    return event


def body_of(response: dict[str, object]) -> Any:
    """Return the decoded JSON body of a proxy response."""
    return json.loads(str(response["body"]))
