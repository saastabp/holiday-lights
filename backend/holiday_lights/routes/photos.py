"""Photo route: issue presigned upload targets for a display's photos (PLAN §6)."""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from http import HTTPStatus

from holiday_lights.context import AppContext
from holiday_lights.errors import ApiError, ErrorCode
from holiday_lights.media import PRESIGN_EXPIRES_SECONDS, photo_keys
from holiday_lights.rate_limit import RateAction
from holiday_lights.store import AddPhotosOutcome, Photo, PhotoStatus
from holiday_lights.validation import parse_photo_upload_request, parse_place_id, read_json_body
from holiday_lights.web import Request, Response

logger = logging.getLogger(__name__)

# A pending item whose upload never arrives expires with it (PLAN §8.1); uploads/ also expires in a day.
PENDING_KEEP_DAYS = 1
# A pending photo holds a place against the display's limit only while its upload may still arrive: the
# target's life, plus time for a slow upload begun at its last moment to finish (PLAN §6).
SLOW_UPLOAD_GRACE = timedelta(minutes=5)
PENDING_HOLDS_PLACE = timedelta(seconds=PRESIGN_EXPIRES_SECONDS) + SLOW_UPLOAD_GRACE


def request_photo_uploads(ctx: AppContext, request: Request) -> Response:
    """Write one ``pending`` photo item per file and return a presigned POST for each.

    Parameters
    ----------
    ctx : AppContext
        App context.
    request : Request
        Path parameter ``placeId``; body ``{files: [{contentType: "image/jpeg", size}]}``.

    Returns
    -------
    Response
        201 ``{uploads: [{photoId, url, fields}]}``.

    Raises
    ------
    ApiError
        ``validation_failed``, ``forbidden`` (blocked client), ``rate_limited``, ``not_found`` (no such
        visible display this season) or ``limit_reached`` (approved photos and recent pending ones would
        pass the limit).
    """
    limits = ctx.config.shared.limits
    place_id = parse_place_id(request.path_params.get("placeId"))
    client = ctx.client_hash(request)
    body = parse_photo_upload_request(read_json_body(request, limits.request_body_max_bytes), limits)
    ctx.rate_limiter.check(client, RateAction.PHOTOS, len(body.sizes))
    now = ctx.clock()
    season = ctx.season_of(now)
    expires = int((now + timedelta(days=PENDING_KEEP_DAYS)).timestamp())
    photos = []
    upload_keys = []
    for _ in body.sizes:
        photo_id = str(uuid.uuid4())
        keys = photo_keys(season, place_id, photo_id)
        upload_keys.append(keys.upload)
        photos.append(
            Photo(
                photo_id=photo_id,
                place_id=place_id,
                status=PhotoStatus.PENDING,
                full_key=keys.full,
                thumb_key=keys.thumb,
                created_at=now,
                client_hash=client,
                expires_at=expires,
            )
        )
    outcome = ctx.store.add_pending_photos(
        season, place_id, photos, limits.approved_photos_per_display, now - PENDING_HOLDS_PLACE
    )
    if outcome is AddPhotosOutcome.LIMIT_REACHED:
        raise ApiError(ErrorCode.LIMIT_REACHED, "This display already has as many photos as it can hold.")
    if outcome is not AddPhotosOutcome.ADDED:
        raise ApiError(ErrorCode.NOT_FOUND, "That display isn't on the map.")
    uploads = []
    for photo, upload_key in zip(photos, upload_keys, strict=True):
        target = ctx.media.presign_upload(
            upload_key, limits.photo_content_type, limits.photo_min_bytes, limits.photo_max_bytes
        )
        uploads.append({"photoId": photo.photo_id, "url": target.url, "fields": target.fields})
    logger.info("photos.targets place_id=%s season=%d count=%d", place_id, season, len(uploads))
    return Response(HTTPStatus.CREATED, {"uploads": uploads})
