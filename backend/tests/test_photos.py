"""The photo upload route, the store's photo items, and photos in the display JSON."""

from __future__ import annotations

import base64
import json
import uuid
from datetime import datetime, timedelta
from typing import Any

import boto3
import pytest

from holiday_lights.context import AppContext
from holiday_lights.errors import ApiError
from holiday_lights.media import PRESIGN_EXPIRES_SECONDS, photo_keys
from holiday_lights.rate_limit import RateAction, client_hash
from holiday_lights.router import handle_api_event
from holiday_lights.routes.photos import PENDING_HOLDS_PLACE
from holiday_lights.store import (
    AddPhotosOutcome,
    ApproveOutcome,
    Coordinates,
    Display,
    Photo,
    PhotoStatus,
    Screening,
    Store,
    Visibility,
    display_sk,
    season_pk,
)
from tests.conftest import (
    CLIENT_IP,
    IP_SALT,
    MEDIA_BUCKET,
    PLACE_ID,
    REGION,
    TABLE,
    Clock,
    body_of,
    make_event,
)

SEASON = 2026
ROUTE = "POST /api/displays/{placeId}/photos"
CLIENT = "0123456789abcdef0123456789abcdef"
MAX = 12
SCREENING = Screening("claude", "claude-haiku-5-5", "approve", ("a lit house",))


def files(*sizes: int, content_type: str = "image/jpeg") -> dict[str, object]:
    return {"files": [{"contentType": content_type, "size": size} for size in sizes]}


def ask(ctx: AppContext, body: object, place_id: str = PLACE_ID) -> dict[str, object]:
    return handle_api_event(ctx, make_event(ROUTE, body=body, path={"placeId": place_id}))


def add_display(store: Store, clock: Clock, place_id: str = PLACE_ID, photo_count: int = 0) -> None:
    coords = Coordinates(22.07, -159.32, clock.now)
    display = Display(place_id, coords, Visibility.VISIBLE, 0, photo_count, clock.now, CLIENT)
    assert store.create_display(SEASON, display, None)


def pending(clock: Clock, expires_in: timedelta = timedelta(days=1), place_id: str = PLACE_ID) -> Photo:
    photo_id = str(uuid.uuid4())
    keys = photo_keys(SEASON, place_id, photo_id)
    expires = int((clock.now + expires_in).timestamp())
    return Photo(
        photo_id, place_id, PhotoStatus.PENDING, keys.full, keys.thumb, clock.now, CLIENT, expires_at=expires
    )


def photo_count(store: Store) -> int:
    display = store.get_display(SEASON, PLACE_ID)
    assert display is not None
    return display.photo_count


def status_of(store: Store, photo: Photo) -> PhotoStatus:
    current = store.get_photo(SEASON, PLACE_ID, photo.photo_id)
    assert current is not None
    return current.status


def details(ctx: AppContext) -> Any:
    event = make_event("GET /api/displays/{placeId}", path={"placeId": PLACE_ID})
    return body_of(handle_api_event(ctx, event))


def approved(store: Store, clock: Clock, caption: str | None = "Rooftop reindeer") -> Photo:
    photo = pending(clock)
    assert store.add_pending_photos(SEASON, PLACE_ID, [photo], MAX, clock.now) is AddPhotosOutcome.ADDED
    outcome = store.approve_photo(
        SEASON, photo, from_status=PhotoStatus.PENDING, caption=caption, screening=SCREENING, max_photos=MAX
    )
    assert outcome is ApproveOutcome.APPROVED
    return photo


@pytest.fixture
def display(store: Store, clock: Clock) -> None:
    add_display(store, clock)


# ---------------------------------------------------------------- route


def test_each_file_gets_a_pending_item_and_a_locked_down_upload_form(ctx, store, clock, display):
    response = ask(ctx, files(250_000, 4_000_000))
    assert response["statusCode"] == 201
    uploads = body_of(response)["uploads"]
    assert len(uploads) == 2
    for upload in uploads:
        photo = store.get_photo(SEASON, PLACE_ID, upload["photoId"])
        assert photo is not None
        assert photo.status is PhotoStatus.PENDING
        assert photo.client_hash == client_hash(IP_SALT, CLIENT_IP)
        assert photo.expires_at == int((clock.now + timedelta(days=1)).timestamp())
        # Virtual-hosted and regional, matching the CSP's connect-src and the bucket's CORS.
        assert upload["url"] == f"https://{MEDIA_BUCKET}.s3.{REGION}.amazonaws.com/"
        key = photo_keys(SEASON, PLACE_ID, upload["photoId"]).upload
        fields = upload["fields"]
        assert fields["key"] == key
        assert fields["Content-Type"] == "image/jpeg"
        policy = json.loads(base64.b64decode(fields["policy"]))
        conditions = policy["conditions"]
        assert {"key": key} in conditions
        assert {"bucket": MEDIA_BUCKET} in conditions
        assert {"Content-Type": "image/jpeg"} in conditions
        assert ["content-length-range", 1024, 5_242_880] in conditions
        expiration = datetime.fromisoformat(policy["expiration"].replace("Z", "+00:00"))
        lifetime = expiration - datetime.now(expiration.tzinfo)
        assert timedelta(0) < lifetime <= timedelta(seconds=PRESIGN_EXPIRES_SECONDS)
    # The display shows nothing until a photo is approved.
    assert details(ctx)["photos"] == []


@pytest.mark.parametrize(
    "body",
    [
        files(),
        files(2000, 2000, 2000, 2000),
        files(500),
        files(5_242_881),
        files(2000, content_type="image/png"),
        {"files": [{"contentType": "image/jpeg", "size": 2000, "name": "x.jpg"}]},
        {"files": [{"contentType": "image/jpeg", "size": "2000"}]},
        {"files": [{"contentType": "image/jpeg", "size": True}]},
        {"files": files(2000)["files"], "extra": 1},
        {"files": "x"},
        [],
    ],
)
def test_bad_requests_are_refused_and_write_nothing(ctx, store, display, body):
    response = ask(ctx, body)
    assert response["statusCode"] == 400
    assert body_of(response)["error"]["code"] == "validation_failed"
    entry = store.display_entry(SEASON, PLACE_ID)
    assert entry is not None
    assert entry.photos == ()


def test_unknown_or_hidden_display_is_404(ctx, store, display):
    assert ask(ctx, files(2000), "ChIJunknownPlace01")["statusCode"] == 404
    store.set_status(SEASON, display_sk(PLACE_ID), Visibility.HIDDEN)
    assert ask(ctx, files(2000))["statusCode"] == 404
    assert ask(ctx, files(2000), "not a place id")["statusCode"] == 400


def test_approved_and_recent_pending_photos_count_against_the_limit(ctx, store, clock):
    add_display(store, clock, photo_count=10)
    assert ask(ctx, files(2000))["statusCode"] == 201  # 10 approved + 1 pending
    response = ask(ctx, files(2000, 2000))
    assert response["statusCode"] == 409
    assert body_of(response)["error"]["code"] == "limit_reached"
    # While its upload may still arrive, the pending photo holds its place.
    clock.now += PENDING_HOLDS_PLACE - timedelta(seconds=1)
    assert ask(ctx, files(2000, 2000))["statusCode"] == 409
    # After that, an abandoned upload no longer blocks the display, though its item lives on for a day.
    clock.now += timedelta(seconds=2)
    assert ask(ctx, files(2000, 2000))["statusCode"] == 201
    entry = store.display_entry(SEASON, PLACE_ID)
    assert entry is not None
    assert len([photo for photo in entry.photos if photo.status is PhotoStatus.PENDING]) == 3


def test_the_rate_limit_counts_each_photo(ctx, display):
    assert ask(ctx, files(2000, 2000, 2000))["statusCode"] == 201
    client = client_hash(IP_SALT, CLIENT_IP)
    # 3 counted by the request; 17 more reach the limit of 20, and one more is over it.
    ctx.rate_limiter.check(client, RateAction.PHOTOS, 17)
    with pytest.raises(ApiError, match="(?i)too many|slow down|try again"):
        ctx.rate_limiter.check(client, RateAction.PHOTOS, 1)


# ---------------------------------------------------------------- store


def test_approval_counts_once_and_respects_the_limit(store: Store, clock: Clock, display: None):
    photo = pending(clock)
    store.add_pending_photos(SEASON, PLACE_ID, [photo], MAX, clock.now)
    def approve(target: Photo, max_photos: int = MAX) -> ApproveOutcome:
        return store.approve_photo(
            SEASON,
            target,
            from_status=PhotoStatus.PENDING,
            caption="Lit palm",
            screening=SCREENING,
            max_photos=max_photos,
        )

    assert approve(photo) is ApproveOutcome.APPROVED
    assert approve(photo) is ApproveOutcome.NOT_IN_STATE
    stored = store.get_photo(SEASON, PLACE_ID, photo.photo_id)
    assert stored is not None
    assert (stored.status, stored.caption, stored.expires_at) == (PhotoStatus.APPROVED, "Lit palm", None)
    assert stored.screening == SCREENING
    assert photo_count(store) == 1
    # A full display refuses the approval and leaves the photo pending.
    full = pending(clock)
    store.add_pending_photos(SEASON, PLACE_ID, [full], MAX, clock.now)
    assert approve(full, max_photos=1) is ApproveOutcome.DISPLAY_FULL
    assert status_of(store, full) is PhotoStatus.PENDING


def test_approval_of_a_photo_whose_display_was_deleted(store, clock, display):
    photo = pending(clock)
    store.add_pending_photos(SEASON, PLACE_ID, [photo], MAX, clock.now)
    # Only the display item goes, as if the owner deleted it while the photo was being screened.
    boto3.client("dynamodb", region_name=REGION).delete_item(
        TableName=TABLE, Key={"PK": {"S": season_pk(SEASON)}, "SK": {"S": display_sk(PLACE_ID)}}
    )
    outcome = store.approve_photo(
        SEASON, photo, from_status=PhotoStatus.PENDING, caption=None, screening=SCREENING, max_photos=MAX
    )
    assert outcome is ApproveOutcome.DISPLAY_MISSING
    assert status_of(store, photo) is PhotoStatus.PENDING


def test_close_photo_only_to_rejected_or_review(store: Store, clock: Clock, display: None):
    photo = pending(clock)
    store.add_pending_photos(SEASON, PLACE_ID, [photo], MAX, clock.now)
    with pytest.raises(ValueError, match="cannot move a photo to approved"):
        store.close_photo(
            SEASON,
            photo,
            from_status=PhotoStatus.PENDING,
            to_status=PhotoStatus.APPROVED,
            caption=None,
            screening=None,
            expires_at=None,
        )
    def hold() -> bool:
        return store.close_photo(
            SEASON,
            photo,
            from_status=PhotoStatus.PENDING,
            to_status=PhotoStatus.REVIEW,
            caption="Suggested",
            screening=SCREENING,
            expires_at=None,
        )

    assert hold()
    assert not hold()
    held = store.get_photo(SEASON, PLACE_ID, photo.photo_id)
    assert held is not None
    assert (held.status, held.expires_at, held.caption) == (PhotoStatus.REVIEW, None, "Suggested")
    assert [p.photo_id for p in store.photos_with_status(SEASON, PhotoStatus.REVIEW)] == [photo.photo_id]
    assert store.photos_with_status(SEASON, PhotoStatus.PENDING) == []


def test_deleting_an_approved_photo_takes_it_off_the_count(store, clock, display):
    photo = approved(store, clock)
    assert photo_count(store) == 1
    current = store.get_photo(SEASON, PLACE_ID, photo.photo_id)
    assert current is not None
    assert store.delete_photo(SEASON, current)
    assert store.get_photo(SEASON, PLACE_ID, photo.photo_id) is None
    assert photo_count(store) == 0
    assert not store.delete_photo(SEASON, current)


def test_delete_display_removes_its_photo_items(store, clock, display):
    approved(store, clock)
    store.add_pending_photos(SEASON, PLACE_ID, [pending(clock)], MAX, clock.now)
    store.delete_display(SEASON, PLACE_ID)
    assert store.display_entry(SEASON, PLACE_ID) is None
    assert store.photos_with_status(SEASON, PhotoStatus.APPROVED) == []


# ---------------------------------------------------------------- display JSON


def test_list_and_details_show_only_approved_photos(ctx, store, clock, geocoder, display):
    first = approved(store, clock, caption="Rooftop reindeer and a lit palm tree")
    clock.now += timedelta(minutes=1)
    second = approved(store, clock, caption=None)
    store.add_pending_photos(SEASON, PLACE_ID, [pending(clock)], MAX, clock.now)
    listing = body_of(handle_api_event(ctx, make_event("GET /api/displays")))
    (item,) = listing["displays"]
    assert item["photoCount"] == 2
    assert item["summary"] == "Rooftop reindeer and a lit palm tree"
    first_keys = photo_keys(SEASON, PLACE_ID, first.photo_id)
    assert item["thumbUrl"] == "/" + first_keys.thumb
    shown = details(ctx)
    assert shown["photos"] == [
        {
            "id": first.photo_id,
            "url": "/" + first_keys.full,
            "thumbUrl": "/" + first_keys.thumb,
            "caption": "Rooftop reindeer and a lit palm tree",
        },
        {
            "id": second.photo_id,
            "url": "/" + photo_keys(SEASON, PLACE_ID, second.photo_id).full,
            "thumbUrl": "/" + photo_keys(SEASON, PLACE_ID, second.photo_id).thumb,
        },
    ]
    # Photo items never leak who uploaded them or how they were screened.
    text = json.dumps(shown)
    assert CLIENT not in text
    assert "claude" not in text


def test_without_a_caption_the_summary_falls_back_to_the_first_note(ctx, store, clock, geocoder):
    from tests.test_router import add

    add(ctx, geocoder, note="Big tree")
    approved(store, clock, caption=None)
    (item,) = body_of(handle_api_event(ctx, make_event("GET /api/displays")))["displays"]
    assert item["summary"] == "Big tree"
    # A site path that CloudFront serves, never the bucket's own address.
    assert item["thumbUrl"].startswith("/photos/2026/")
    assert item["thumbUrl"].endswith("-thumb.jpg")
