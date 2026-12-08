"""Publish an approved photo: write its files, approve its item, and take the files down if that fails.

Used by the photo processor (approving a ``pending`` photo) and the owner CLI (approving one in review).
"""

from __future__ import annotations

import logging

from holiday_lights.images import ProcessedPhoto
from holiday_lights.media import MediaBucket
from holiday_lights.store import ApproveOutcome, Photo, PhotoStatus, Screening, Store

logger = logging.getLogger(__name__)


def publish_photo(
    store: Store,
    media: MediaBucket,
    season: int,
    photo: Photo,
    processed: ProcessedPhoto,
    *,
    from_status: PhotoStatus,
    caption: str | None,
    screening: Screening | None,
    max_photos: int,
) -> ApproveOutcome:
    """Write a photo's published files, then approve it and count it on its display in one transaction.

    The files go first, so an approved item never points at missing files. If the approval doesn't
    happen, the files come down again, unless another run approved the same photo (both wrote the same
    keys).

    Parameters
    ----------
    store : Store
        Table access.
    media : MediaBucket
        The media bucket.
    season : int
        Season year.
    photo : Photo
        The photo, as read.
    processed : ProcessedPhoto
        Its re-encoded versions.
    from_status : PhotoStatus
        The status it must still have (``PENDING`` or ``REVIEW``).
    caption : str or None
        Caption to set.
    screening : Screening or None
        Screening record to set; None keeps the one it has.
    max_photos : int
        Most approved photos a display may hold.

    Returns
    -------
    ApproveOutcome
        ``APPROVED``, or why not; only ``APPROVED`` leaves files published by this call.
    """
    media.put_jpeg(photo.full_key, processed.full)
    media.put_jpeg(photo.thumb_key, processed.thumb)
    outcome = store.approve_photo(
        season,
        photo,
        from_status=from_status,
        caption=caption,
        screening=screening,
        max_photos=max_photos,
    )
    if outcome is ApproveOutcome.APPROVED:
        return outcome
    if outcome is ApproveOutcome.NOT_IN_STATE:
        current = store.get_photo(season, photo.place_id, photo.photo_id)
        if current is not None and current.status is PhotoStatus.APPROVED:
            logger.info("photo.approved_elsewhere photo_id=%s; files kept", photo.photo_id)
            return outcome
    media.delete(photo.full_key, photo.thumb_key)
    logger.info("photo.unpublished photo_id=%s reason=%s", photo.photo_id, outcome)
    return outcome
