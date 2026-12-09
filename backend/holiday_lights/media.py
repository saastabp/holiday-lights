"""The media bucket: its key layout, presigned POST uploads, and the object reads and writes (PLAN §8.2)."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from botocore.config import Config
from botocore.exceptions import ClientError

from holiday_lights.validation import PLACE_ID_PATTERN

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

logger = logging.getLogger(__name__)

UPLOADS_PREFIX = "uploads"
PHOTOS_PREFIX = "photos"
REVIEW_PREFIX = "review"
KEY_SEPARATOR = "/"
JPEG_SUFFIX = ".jpg"
THUMB_SUFFIX = "-thumb.jpg"
SEASON_DIGITS = 4
UUID4_VERSION = 4
# Parts of a photo key: <prefix>/<season>/<placeId>/<file name>
PHOTO_KEY_PARTS = 4
# How long a browser has to start its upload (PLAN §8.2).
PRESIGN_EXPIRES_SECONDS = 600
# How long the owner's temporary link to a photo waiting for review works (moderate CLI, dashboard widget).
REVIEW_LINK_SECONDS = 3600
# Published photo keys never change, so browsers and CloudFront may keep them for a year.
PHOTO_CACHE_CONTROL = "public, max-age=31536000, immutable"
# SigV4 and virtual-hosted URLs give https://<bucket>.s3.<region>.amazonaws.com/, the origin the site's CSP
# connect-src allows for uploads.
S3_CLIENT_CONFIG = Config(
    signature_version="s3v4",
    s3={"addressing_style": "virtual"},
    connect_timeout=2,
    read_timeout=10,
    retries={"mode": "standard", "max_attempts": 3},
)
# The error codes S3 answers a GetObject with when the key isn't there.
MISSING_OBJECT_CODES = frozenset({"NoSuchKey", "404"})


class ObjectTooLargeError(Exception):
    """An object is bigger than the caller allows, so it was not read."""


class ObjectMissingError(Exception):
    """An object does not exist: never written, expired, or already deleted."""


@dataclass(frozen=True)
class PhotoKeys:
    """Every S3 key one photo can have.

    Parameters
    ----------
    upload : str
        Where the browser uploads it (``uploads/``, expires after a day).
    full, thumb : str
        Where it is published once approved (``photos/``, served by CloudFront).
    review : str
        Where a copy waits for the owner (``review/``, expires after 30 days).
    """

    upload: str
    full: str
    thumb: str
    review: str


@dataclass(frozen=True)
class PhotoRef:
    """The photo an upload key or a public photo path names.

    Parameters
    ----------
    season : int
        Season year.
    place_id : str
        The display's place ID.
    photo_id : str
        The photo's ID (a uuid4).
    """

    season: int
    place_id: str
    photo_id: str


@dataclass(frozen=True)
class UploadTarget:
    """A presigned POST: the form the browser sends its file with.

    Parameters
    ----------
    url : str
        Where to POST.
    fields : dict of str to str
        Form fields to send before the file.
    """

    url: str
    fields: dict[str, str]


def photo_keys(season: int, place_id: str, photo_id: str) -> PhotoKeys:
    """Return the keys of a photo.

    Parameters
    ----------
    season : int
        Season year.
    place_id : str
        The display's place ID.
    photo_id : str
        The photo's ID.

    Returns
    -------
    PhotoKeys
        Its upload, published and review keys.

    Examples
    --------
    >>> photo_keys(2026, "ChIJabc123456", "0b6e…").thumb
    'photos/2026/ChIJabc123456/0b6e…-thumb.jpg'
    """
    path = KEY_SEPARATOR.join((str(season), place_id, photo_id))
    return PhotoKeys(
        upload=f"{UPLOADS_PREFIX}/{path}{JPEG_SUFFIX}",
        full=f"{PHOTOS_PREFIX}/{path}{JPEG_SUFFIX}",
        thumb=f"{PHOTOS_PREFIX}/{path}{THUMB_SUFFIX}",
        review=f"{REVIEW_PREFIX}/{path}{JPEG_SUFFIX}",
    )


def _is_uuid4(value: str) -> bool:
    """Return whether a string is a lowercase, hyphenated uuid4."""
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        return False
    return parsed.version == UUID4_VERSION and str(parsed) == value


def _parse_photo_key(key: str, prefix: str, suffixes: tuple[str, ...]) -> PhotoRef | None:
    """Read ``<prefix>/<season>/<placeId>/<photoId><suffix>`` exactly as this app writes it, else None."""
    parts = key.split(KEY_SEPARATOR)
    if len(parts) != PHOTO_KEY_PARTS or parts[0] != prefix:
        return None
    season, place_id, name = parts[1:]
    # The longest suffix first: "-thumb.jpg" also ends with ".jpg".
    suffix = next((s for s in sorted(suffixes, key=len, reverse=True) if name.endswith(s)), None)
    if suffix is None:
        return None
    photo_id = name.removesuffix(suffix)
    valid = (
        len(season) == SEASON_DIGITS
        and season.isascii()
        and season.isdigit()
        and PLACE_ID_PATTERN.fullmatch(place_id) is not None
        and _is_uuid4(photo_id)
    )
    return PhotoRef(int(season), place_id, photo_id) if valid else None


def parse_upload_key(key: str) -> PhotoRef | None:
    """Read an upload key, accepting only the exact layout the photo route issues.

    Parameters
    ----------
    key : str
        S3 object key, already URL-decoded.

    Returns
    -------
    PhotoRef or None
        The photo it names, or None if it is not an upload key this app made.

    Examples
    --------
    >>> parse_upload_key("uploads/2026/ChIJabc123456/9f1c2c1e-8a39-4c1e-9a58-2f2b7d6b1e0a.jpg").season
    2026
    >>> parse_upload_key("uploads/2026/../x.jpg") is None
    True
    """
    return _parse_photo_key(key, UPLOADS_PREFIX, (JPEG_SUFFIX,))


def public_path(key: str) -> str:
    """Return the site path a published photo is served at (CloudFront's ``/photos/*`` behaviour).

    Parameters
    ----------
    key : str
        A ``photos/`` key.

    Returns
    -------
    str
        The path, for example ``/photos/2026/<placeId>/<photoId>.jpg``.

    Raises
    ------
    ValueError
        If the key is not under ``photos/``.
    """
    if not key.startswith(f"{PHOTOS_PREFIX}{KEY_SEPARATOR}"):
        raise ValueError(f"{key} is not a published photo key")
    return f"{KEY_SEPARATOR}{key}"


def parse_public_path(path: str) -> PhotoRef | None:
    """Read the site path of a published photo or its thumbnail: the reverse of ``public_path``.

    Parameters
    ----------
    path : str
        A URL path as the site serves it, for example ``/photos/2026/<placeId>/<photoId>-thumb.jpg``.

    Returns
    -------
    PhotoRef or None
        The photo it names, or None if it is not the path of a photo this app published.

    Examples
    --------
    >>> ref = parse_public_path("/photos/2026/ChIJabc123456/9f1c2c1e-8a39-4c1e-9a58-2f2b7d6b1e0a-thumb.jpg")
    >>> (ref.season, ref.photo_id)
    (2026, '9f1c2c1e-8a39-4c1e-9a58-2f2b7d6b1e0a')
    >>> parse_public_path("/uploads/2026/ChIJabc123456/9f1c2c1e-8a39-4c1e-9a58-2f2b7d6b1e0a.jpg") is None
    True
    """
    if not path.startswith(KEY_SEPARATOR):
        return None
    return _parse_photo_key(path.removeprefix(KEY_SEPARATOR), PHOTOS_PREFIX, (JPEG_SUFFIX, THUMB_SUFFIX))


class MediaBucket:
    """Reads and writes the media bucket.

    Parameters
    ----------
    client : S3Client
        Shared S3 client, made with ``S3_CLIENT_CONFIG``.
    bucket : str
        Bucket name.
    """

    def __init__(self, client: S3Client, bucket: str) -> None:
        self._client = client
        self._bucket = bucket

    @property
    def bucket(self) -> str:
        """Return the bucket name.

        Returns
        -------
        str
            The name.
        """
        return self._bucket

    def presign_upload(self, key: str, content_type: str, min_bytes: int, max_bytes: int) -> UploadTarget:
        """Sign a POST that can upload one file of one type and size range to one exact key.

        Parameters
        ----------
        key : str
            The upload key.
        content_type : str
            The only ``Content-Type`` allowed.
        min_bytes, max_bytes : int
            The allowed size range, which S3 enforces.

        Returns
        -------
        UploadTarget
            URL and form fields, valid for ``PRESIGN_EXPIRES_SECONDS``.
        """
        post = self._client.generate_presigned_post(
            Bucket=self._bucket,
            Key=key,
            Fields={"Content-Type": content_type},
            Conditions=[{"Content-Type": content_type}, ["content-length-range", min_bytes, max_bytes]],
            ExpiresIn=PRESIGN_EXPIRES_SECONDS,
        )
        logger.info("s3.presign key=%s expires_s=%d", key, PRESIGN_EXPIRES_SECONDS)
        fields = {name: str(value) for name, value in post["fields"].items()}
        return UploadTarget(url=post["url"], fields=fields)

    def read(self, key: str, max_bytes: int) -> bytes:
        """Read a whole object, refusing one larger than a limit.

        Parameters
        ----------
        key : str
            Object key.
        max_bytes : int
            Largest object to read.

        Returns
        -------
        bytes
            The object's bytes.

        Raises
        ------
        ObjectMissingError
            If it does not exist.
        ObjectTooLargeError
            If the object is larger than ``max_bytes``.
        botocore.exceptions.ClientError
            If it cannot be read for any other reason.
        """
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=key)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in MISSING_OBJECT_CODES:
                raise ObjectMissingError(f"{key} does not exist") from exc
            raise
        with response["Body"] as body:
            if response["ContentLength"] > max_bytes:
                raise ObjectTooLargeError(f"{key} is {response['ContentLength']} bytes, over {max_bytes}")
            data = body.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ObjectTooLargeError(f"{key} is over {max_bytes} bytes")
        logger.info("s3.get key=%s bytes=%d", key, len(data))
        return data

    def put_jpeg(self, key: str, data: bytes) -> None:
        """Write a published JPEG, cacheable for a long time.

        Parameters
        ----------
        key : str
            Object key.
        data : bytes
            JPEG bytes.
        """
        self._client.put_object(
            Bucket=self._bucket,
            Key=key,
            Body=data,
            ContentType="image/jpeg",
            CacheControl=PHOTO_CACHE_CONTROL,
        )
        logger.info("s3.put key=%s bytes=%d", key, len(data))

    def copy(self, source: str, target: str) -> None:
        """Copy an object within the bucket.

        Parameters
        ----------
        source, target : str
            Object keys.
        """
        self._client.copy_object(
            Bucket=self._bucket, Key=target, CopySource={"Bucket": self._bucket, "Key": source}
        )
        logger.info("s3.copy from=%s to=%s", source, target)

    def delete(self, *keys: str) -> None:
        """Delete objects; a key that does not exist is not an error.

        Parameters
        ----------
        *keys : str
            Object keys.
        """
        for key in keys:
            self._client.delete_object(Bucket=self._bucket, Key=key)
            logger.info("s3.delete key=%s", key)

    def presigned_get(self, key: str, expires_seconds: int) -> str:
        """Return a temporary link to a private object (the owner CLI and the dashboard show review copies).

        The link itself is never logged: anyone holding it can read the object until it expires.

        Parameters
        ----------
        key : str
            Object key.
        expires_seconds : int
            How long the link works.

        Returns
        -------
        str
            The link.
        """
        url = self._client.generate_presigned_url(
            "get_object", Params={"Bucket": self._bucket, "Key": key}, ExpiresIn=expires_seconds
        )
        logger.info("s3.presign_get key=%s expires_s=%d", key, expires_seconds)
        return url
