"""DynamoDB access for the single table: keys, item mapping and conditional writes (PLAN §8.1)."""

from __future__ import annotations

import logging
import secrets
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from botocore.exceptions import ClientError

if TYPE_CHECKING:
    from mypy_boto3_dynamodb import DynamoDBClient
    from mypy_boto3_dynamodb.type_defs import (
        AttributeValueTypeDef,
        QueryInputTypeDef,
        TransactWriteItemTypeDef,
        UpdateItemInputTypeDef,
    )

logger = logging.getLogger(__name__)

KEY_SEPARATOR = "#"
SEASON_PREFIX = "SEASON#"
DISPLAY_PREFIX = "DISPLAY#"
NOTE_MARKER = "#NOTE#"
PHOTO_MARKER = "#PHOTO#"
REPORTS_PREFIX = "REPORTS#"
# Every block shares one partition, so the CLI lists them with a Query and the API checks one with a GetItem.
BLOCKS_PK = "BLOCKS"
# The photo processor's daily count of Claude calls; one item per day (PLAN §8.1).
SCREENING_CAP_PK = "CAP#screening"
# The api Lambda's daily count of Claude calls for notes, kept apart from the photos' (PLAN §7.5).
NOTE_SCREENING_CAP_PK = "CAP#note-screening"
# A day's screening counter outlives its day a little, then TTL removes it.
CAP_COUNTER_KEEP_DAYS = 2
# Rejected photo items are kept this long for the record, then TTL removes them (PLAN §8.4).
REJECTED_PHOTO_KEEP_DAYS = 30
ID_RANDOM_BYTES = 4
ID_TIME_FORMAT = "%Y%m%dT%H%M%S%fZ"
ISO_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
CONDITION_FAILED = "ConditionalCheckFailed"
ITEM_NOT_EXISTS = "attribute_not_exists(PK)"
ITEM_EXISTS = "attribute_exists(PK)"
# The display attributes that hold Google content (PLAN §8.3); all three are present, or none.
COORDINATE_ATTRIBUTES = ("lat", "lng", "geocodedAt")

Item = dict[str, "AttributeValueTypeDef"]


class StoreDataError(Exception):
    """An item in the table does not have the expected shape."""


class ItemKind(StrEnum):
    """The ``kind`` attribute that says what an item is."""

    DISPLAY = "display"
    NOTE = "note"
    PHOTO = "photo"
    REPORT = "report"
    BLOCK = "block"


class Visibility(StrEnum):
    """Whether a display or note is shown."""

    VISIBLE = "visible"
    HIDDEN = "hidden"


class AddNoteOutcome(StrEnum):
    """Result of adding a note to an existing display."""

    ADDED = "added"
    NOT_FOUND = "not_found"
    HIDDEN = "hidden"
    LIMIT_REACHED = "limit_reached"


class PhotoStatus(StrEnum):
    """Where a photo is in screening (PLAN §7.2)."""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    REVIEW = "review"


class AddPhotosOutcome(StrEnum):
    """Result of adding pending photos to a display."""

    ADDED = "added"
    NOT_FOUND = "not_found"
    HIDDEN = "hidden"
    LIMIT_REACHED = "limit_reached"


class ApproveOutcome(StrEnum):
    """Result of approving a photo."""

    APPROVED = "approved"
    # The photo was no longer in the expected state: another run (or the owner) already dealt with it.
    NOT_IN_STATE = "not_in_state"
    DISPLAY_FULL = "display_full"
    DISPLAY_MISSING = "display_missing"


@dataclass(frozen=True)
class Coordinates:
    """A location from Google. It is Google content, kept at most 30 days, so it carries ``geocoded_at``.

    Parameters
    ----------
    lat, lng : float
        Location in decimal degrees.
    geocoded_at : datetime
        When Google returned it; the refresh job renews it before it is 30 days old (PLAN §7.3, §8.3).
    """

    lat: float
    lng: float
    geocoded_at: datetime


@dataclass(frozen=True)
class Display:
    """A display in one season.

    Parameters
    ----------
    place_id : str
        Google place ID; the display's key.
    coords : Coordinates or None
        Location from Google. None only for a hidden display whose place ID Google retired: its coordinates
        could no longer be refreshed, so they were removed (PLAN §7.3).
    status : Visibility
        Shown or hidden.
    note_count : int
        Notes it holds (hidden ones included); enforces the per-display limit.
    photo_count : int
        Approved photos.
    created_at : datetime
        When it was added.
    client_hash : str
        Hashed client IP of whoever added it.
    """

    place_id: str
    coords: Coordinates | None
    status: Visibility
    note_count: int
    photo_count: int
    created_at: datetime
    client_hash: str

    def map_coords(self) -> Coordinates | None:
        """Return where the display is shown on the map, or None if it is not shown.

        Returns
        -------
        Coordinates or None
            The coordinates of a visible display; None for a hidden one, or one without coordinates.
        """
        if self.status is not Visibility.VISIBLE:
            return None
        return self.coords


@dataclass(frozen=True)
class Note:
    """A note on a display.

    Parameters
    ----------
    note_id : str
        Time-ordered ID.
    place_id : str
        The display's place ID.
    text : str
        Normalised plain text.
    status : Visibility
        Shown or hidden.
    created_at : datetime
        When it was added.
    client_hash : str
        Hashed client IP of the author.
    screening : Screening or None, optional
        How it was screened; set on notes saved while note screening is on (PLAN §7.5).
    """

    note_id: str
    place_id: str
    text: str
    status: Visibility
    created_at: datetime
    client_hash: str
    screening: Screening | None = None


@dataclass(frozen=True)
class Screening:
    """How a photo or a note was screened, kept on its item for the owner.

    Parameters
    ----------
    mode : str
        ``claude`` or ``manual`` for a photo; ``claude`` for a note.
    model : str or None
        The Claude model asked, if one was.
    decision : str
        ``approve``, ``reject`` or ``review``.
    reasons : tuple of str
        Short reasons for the decision.
    category : str or None, optional
        A note's category from Claude, such as ``fine`` or ``spam``; photos have none.
    """

    mode: str
    model: str | None
    decision: str
    reasons: tuple[str, ...]
    category: str | None = None


@dataclass(frozen=True)
class Photo:
    """A photo uploaded for a display.

    Parameters
    ----------
    photo_id : str
        A uuid4.
    place_id : str
        The display's place ID.
    status : PhotoStatus
        Where it is in screening.
    full_key, thumb_key : str
        S3 keys it is published under once approved.
    created_at : datetime
        When its upload target was issued.
    client_hash : str
        Hashed client IP of the uploader.
    caption : str or None
        Short description, shown under the photo and used as its alt text.
    screening : Screening or None
        How it was screened; None until it has been.
    expires_at : int or None
        Epoch seconds when DynamoDB TTL may delete the item (pending and rejected photos only).
    """

    photo_id: str
    place_id: str
    status: PhotoStatus
    full_key: str
    thumb_key: str
    created_at: datetime
    client_hash: str
    caption: str | None = None
    screening: Screening | None = None
    expires_at: int | None = None


@dataclass(frozen=True)
class DisplayEntry:
    """A display with its notes and photos, oldest first.

    Parameters
    ----------
    display : Display
        The display.
    notes : tuple of Note
        All its notes, hidden ones included; callers filter.
    photos : tuple of Photo, optional
        All its photo items, whatever their status; callers filter.
    """

    display: Display
    notes: tuple[Note, ...]
    photos: tuple[Photo, ...] = field(default=())

    def visible_notes(self) -> tuple[Note, ...]:
        """Return the notes that are shown, oldest first.

        Returns
        -------
        tuple of Note
            Visible notes.
        """
        return tuple(note for note in self.notes if note.status is Visibility.VISIBLE)

    def approved_photos(self) -> tuple[Photo, ...]:
        """Return the photos that are shown, oldest first.

        Returns
        -------
        tuple of Photo
            Approved photos.
        """
        return tuple(photo for photo in self.photos if photo.status is PhotoStatus.APPROVED)


@dataclass(frozen=True)
class Report:
    """A visitor's report about a display, note or photo.

    Parameters
    ----------
    report_id : str
        Time-ordered ID.
    season : int
        Season the report was made in.
    place_id : str
        The display.
    target_type : str
        ``display``, ``note`` or ``photo``.
    target_id : str or None
        Note or photo ID.
    reason : str
        One of the configured reasons.
    details : str or None
        Free text.
    created_at : datetime
        When it was made.
    client_hash : str
        Hashed client IP of the reporter.
    resolved : bool
        Whether the owner has dealt with it.
    """

    report_id: str
    season: int
    place_id: str
    target_type: str
    target_id: str | None
    reason: str
    details: str | None
    created_at: datetime
    client_hash: str
    resolved: bool = False


@dataclass(frozen=True)
class Block:
    """A client the owner has blocked from every write.

    Parameters
    ----------
    client_hash : str
        Hashed client IP (the salt changes each season, so a block lasts at most a season).
    reason : str
        The owner's note on why.
    created_at : datetime
        When it was added.
    """

    client_hash: str
    reason: str
    created_at: datetime


def new_item_id(now: datetime) -> str:
    """Return a new ID that sorts by creation time.

    Parameters
    ----------
    now : datetime
        Creation time (UTC).

    Returns
    -------
    str
        For example ``20261207T183000123456Z-1a2b3c4d``.
    """
    return f"{now.astimezone(UTC).strftime(ID_TIME_FORMAT)}-{secrets.token_hex(ID_RANDOM_BYTES)}"


def iso_utc(moment: datetime) -> str:
    """Format a moment as ISO 8601 UTC with a ``Z`` suffix.

    Parameters
    ----------
    moment : datetime
        Timezone-aware moment.

    Returns
    -------
    str
        For example ``2026-12-07T18:30:00Z``.
    """
    return moment.astimezone(UTC).strftime(ISO_FORMAT)


def _parse_iso(value: str) -> datetime:
    """Parse a timestamp written by ``iso_utc``."""
    return datetime.strptime(value, ISO_FORMAT).replace(tzinfo=UTC)


def season_pk(season: int) -> str:
    """Return the partition key of a season.

    Parameters
    ----------
    season : int
        Season year.

    Returns
    -------
    str
        ``SEASON#<yyyy>``.
    """
    return f"{SEASON_PREFIX}{season}"


def display_sk(place_id: str) -> str:
    """Return the sort key of a display.

    Parameters
    ----------
    place_id : str
        Google place ID.

    Returns
    -------
    str
        ``DISPLAY#<placeId>``.
    """
    return f"{DISPLAY_PREFIX}{place_id}"


def note_sk(place_id: str, note_id: str) -> str:
    """Return the sort key of a note.

    Parameters
    ----------
    place_id : str
        Google place ID.
    note_id : str
        Note ID.

    Returns
    -------
    str
        ``DISPLAY#<placeId>#NOTE#<noteId>``.
    """
    return f"{display_sk(place_id)}{NOTE_MARKER}{note_id}"


def photo_sk(place_id: str, photo_id: str) -> str:
    """Return the sort key of a photo.

    Parameters
    ----------
    place_id : str
        Google place ID.
    photo_id : str
        Photo ID.

    Returns
    -------
    str
        ``DISPLAY#<placeId>#PHOTO#<photoId>``.
    """
    return f"{display_sk(place_id)}{PHOTO_MARKER}{photo_id}"


def reports_pk(season: int) -> str:
    """Return the partition key of a season's reports.

    Parameters
    ----------
    season : int
        Season year.

    Returns
    -------
    str
        ``REPORTS#<yyyy>``.
    """
    return f"{REPORTS_PREFIX}{season}"


def _s(value: str) -> AttributeValueTypeDef:
    """Wrap a string attribute."""
    return {"S": value}


def _n(value: float) -> AttributeValueTypeDef:
    """Wrap a number attribute."""
    return {"N": str(value)}


def _get_s(item: Mapping[str, AttributeValueTypeDef], key: str) -> str:
    """Read a required string attribute."""
    value = item.get(key, {}).get("S")
    if value is None:
        raise StoreDataError(f"item is missing string attribute {key}")
    return value


def _get_opt_s(item: Mapping[str, AttributeValueTypeDef], key: str) -> str | None:
    """Read an optional string attribute."""
    return item.get(key, {}).get("S")


def _get_n(item: Mapping[str, AttributeValueTypeDef], key: str) -> str:
    """Read a required number attribute as its string form."""
    value = item.get(key, {}).get("N")
    if value is None:
        raise StoreDataError(f"item is missing number attribute {key}")
    return value


def _display_item(season: int, display: Display) -> Item:
    """Map a display to a DynamoDB item."""
    item: Item = {
        "PK": _s(season_pk(season)),
        "SK": _s(display_sk(display.place_id)),
        "kind": _s(ItemKind.DISPLAY),
        "placeId": _s(display.place_id),
        "status": _s(display.status),
        "noteCount": _n(display.note_count),
        "photoCount": _n(display.photo_count),
        "createdAt": _s(iso_utc(display.created_at)),
        "clientHash": _s(display.client_hash),
    }
    if display.coords is not None:
        item["lat"] = _n(display.coords.lat)
        item["lng"] = _n(display.coords.lng)
        item["geocodedAt"] = _s(iso_utc(display.coords.geocoded_at))
    return item


def _note_item(season: int, note: Note) -> Item:
    """Map a note to a DynamoDB item."""
    item: Item = {
        "PK": _s(season_pk(season)),
        "SK": _s(note_sk(note.place_id, note.note_id)),
        "kind": _s(ItemKind.NOTE),
        "placeId": _s(note.place_id),
        "noteId": _s(note.note_id),
        "text": _s(note.text),
        "status": _s(note.status),
        "createdAt": _s(iso_utc(note.created_at)),
        "clientHash": _s(note.client_hash),
    }
    if note.screening is not None:
        item["screening"] = _screening_value(note.screening)
    return item


def _screening_value(screening: Screening) -> AttributeValueTypeDef:
    """Map a screening record to a DynamoDB map attribute."""
    value: dict[str, AttributeValueTypeDef] = {
        "mode": _s(screening.mode),
        "decision": _s(screening.decision),
        "reasons": {"L": [_s(reason) for reason in screening.reasons]},
    }
    if screening.model is not None:
        value["model"] = _s(screening.model)
    if screening.category is not None:
        value["category"] = _s(screening.category)
    return {"M": value}


def _photo_item(season: int, photo: Photo) -> Item:
    """Map a photo to a DynamoDB item."""
    item: Item = {
        "PK": _s(season_pk(season)),
        "SK": _s(photo_sk(photo.place_id, photo.photo_id)),
        "kind": _s(ItemKind.PHOTO),
        "placeId": _s(photo.place_id),
        "photoId": _s(photo.photo_id),
        "status": _s(photo.status),
        "fullKey": _s(photo.full_key),
        "thumbKey": _s(photo.thumb_key),
        "createdAt": _s(iso_utc(photo.created_at)),
        "clientHash": _s(photo.client_hash),
    }
    if photo.caption is not None:
        item["caption"] = _s(photo.caption)
    if photo.screening is not None:
        item["screening"] = _screening_value(photo.screening)
    if photo.expires_at is not None:
        item["expiresAt"] = _n(photo.expires_at)
    return item


def _report_item(report: Report) -> Item:
    """Map a report to a DynamoDB item."""
    item: Item = {
        "PK": _s(reports_pk(report.season)),
        "SK": _s(report.report_id),
        "kind": _s(ItemKind.REPORT),
        "placeId": _s(report.place_id),
        "targetType": _s(report.target_type),
        "reason": _s(report.reason),
        "createdAt": _s(iso_utc(report.created_at)),
        "clientHash": _s(report.client_hash),
        "resolved": {"BOOL": report.resolved},
    }
    if report.target_id is not None:
        item["targetId"] = _s(report.target_id)
    if report.details is not None:
        item["details"] = _s(report.details)
    return item


def _parse_coords(item: Mapping[str, AttributeValueTypeDef]) -> Coordinates | None:
    """Read a display's coordinates: all three attributes, or None when all are absent."""
    present = [name for name in COORDINATE_ATTRIBUTES if name in item]
    if not present:
        return None
    if len(present) != len(COORDINATE_ATTRIBUTES):
        raise StoreDataError(f"display has only some coordinate attributes: {present}")
    return Coordinates(
        lat=float(_get_n(item, "lat")),
        lng=float(_get_n(item, "lng")),
        geocoded_at=_parse_iso(_get_s(item, "geocodedAt")),
    )


def _parse_display(item: Mapping[str, AttributeValueTypeDef]) -> Display:
    """Map a DynamoDB item to a display."""
    return Display(
        place_id=_get_s(item, "placeId"),
        coords=_parse_coords(item),
        status=Visibility(_get_s(item, "status")),
        note_count=int(_get_n(item, "noteCount")),
        photo_count=int(_get_n(item, "photoCount")),
        created_at=_parse_iso(_get_s(item, "createdAt")),
        client_hash=_get_s(item, "clientHash"),
    )


def _parse_note(item: Mapping[str, AttributeValueTypeDef]) -> Note:
    """Map a DynamoDB item to a note."""
    return Note(
        note_id=_get_s(item, "noteId"),
        place_id=_get_s(item, "placeId"),
        text=_get_s(item, "text"),
        status=Visibility(_get_s(item, "status")),
        created_at=_parse_iso(_get_s(item, "createdAt")),
        client_hash=_get_s(item, "clientHash"),
        screening=_parse_screening(item.get("screening")),
    )


def _parse_screening(value: AttributeValueTypeDef | None) -> Screening | None:
    """Map a DynamoDB map attribute to a screening record, if present."""
    if value is None:
        return None
    fields = value.get("M")
    if fields is None:
        raise StoreDataError("a screening record must be a map")
    reasons = fields.get("reasons", {}).get("L", [])
    return Screening(
        mode=_get_s(fields, "mode"),
        model=_get_opt_s(fields, "model"),
        decision=_get_s(fields, "decision"),
        reasons=tuple(reason["S"] for reason in reasons if "S" in reason),
        category=_get_opt_s(fields, "category"),
    )


def _parse_photo(item: Mapping[str, AttributeValueTypeDef]) -> Photo:
    """Map a DynamoDB item to a photo."""
    expires = item.get("expiresAt", {}).get("N")
    return Photo(
        photo_id=_get_s(item, "photoId"),
        place_id=_get_s(item, "placeId"),
        status=PhotoStatus(_get_s(item, "status")),
        full_key=_get_s(item, "fullKey"),
        thumb_key=_get_s(item, "thumbKey"),
        created_at=_parse_iso(_get_s(item, "createdAt")),
        client_hash=_get_s(item, "clientHash"),
        caption=_get_opt_s(item, "caption"),
        screening=_parse_screening(item.get("screening")),
        expires_at=int(expires) if expires is not None else None,
    )


def _parse_report(season: int, item: Mapping[str, AttributeValueTypeDef]) -> Report:
    """Map a DynamoDB item to a report."""
    return Report(
        report_id=_get_s(item, "SK"),
        season=season,
        place_id=_get_s(item, "placeId"),
        target_type=_get_s(item, "targetType"),
        target_id=_get_opt_s(item, "targetId"),
        reason=_get_s(item, "reason"),
        details=_get_opt_s(item, "details"),
        created_at=_parse_iso(_get_s(item, "createdAt")),
        client_hash=_get_s(item, "clientHash"),
        resolved=item.get("resolved", {}).get("BOOL") is True,
    )


def _block_item(block: Block) -> Item:
    """Map a block to a DynamoDB item."""
    return {
        "PK": _s(BLOCKS_PK),
        "SK": _s(block.client_hash),
        "kind": _s(ItemKind.BLOCK),
        "reason": _s(block.reason),
        "createdAt": _s(iso_utc(block.created_at)),
    }


def _parse_block(item: Mapping[str, AttributeValueTypeDef]) -> Block:
    """Map a DynamoDB item to a block."""
    return Block(
        client_hash=_get_s(item, "SK"),
        reason=_get_s(item, "reason"),
        created_at=_parse_iso(_get_s(item, "createdAt")),
    )


def _cancellation_codes(error: ClientError) -> list[str | None]:
    """Return the cancellation code of each item of a cancelled transaction, in order."""
    reasons = error.response.get("CancellationReasons", [])
    if not isinstance(reasons, list):
        return []
    codes: list[str | None] = []
    for reason in reasons:
        code = reason.get("Code") if isinstance(reason, dict) else None
        codes.append(code if isinstance(code, str) else None)
    return codes


def _first_cancellation_code(error: ClientError) -> str | None:
    """Return the cancellation code of a transaction's first item, if any."""
    codes = _cancellation_codes(error)
    return codes[0] if codes else None


class Store:
    """Reads and writes the app's items in one DynamoDB table.

    Parameters
    ----------
    client : DynamoDBClient
        Shared DynamoDB client, created once at module load.
    table_name : str
        Table name.
    """

    def __init__(self, client: DynamoDBClient, table_name: str) -> None:
        self._client = client
        self._table = table_name

    def _query(
        self,
        pk: str,
        sk_prefix: str | None = None,
        *,
        filter_expression: str | None = None,
        names: Mapping[str, str] | None = None,
        values: Mapping[str, AttributeValueTypeDef] | None = None,
    ) -> Iterator[dict[str, AttributeValueTypeDef]]:
        """Yield every item in a partition, optionally under a sort-key prefix and a filter, page by page."""
        all_values: dict[str, AttributeValueTypeDef] = {":pk": _s(pk), **(values or {})}
        condition = "PK = :pk"
        if sk_prefix is not None:
            condition += " AND begins_with(SK, :prefix)"
            all_values[":prefix"] = _s(sk_prefix)
        request: QueryInputTypeDef = {
            "TableName": self._table,
            "KeyConditionExpression": condition,
            "ExpressionAttributeValues": all_values,
        }
        if filter_expression is not None:
            request["FilterExpression"] = filter_expression
        if names:
            request["ExpressionAttributeNames"] = dict(names)
        while True:
            page = self._client.query(**request)
            yield from page["Items"]
            start_key = page.get("LastEvaluatedKey")
            if not start_key:
                return
            request["ExclusiveStartKey"] = start_key

    @staticmethod
    def _group(items: Iterator[dict[str, AttributeValueTypeDef]], place_id: str | None) -> list[DisplayEntry]:
        """Group display, note and photo items into entries; notes in key (time) order, photos by time."""
        displays: dict[str, Display] = {}
        notes: dict[str, list[Note]] = {}
        photos: dict[str, list[Photo]] = {}
        for item in items:
            kind = _get_opt_s(item, "kind")
            item_place = _get_opt_s(item, "placeId")
            if place_id is not None and item_place != place_id:
                continue
            if kind == ItemKind.DISPLAY:
                display = _parse_display(item)
                displays[display.place_id] = display
            elif kind == ItemKind.NOTE:
                note = _parse_note(item)
                notes.setdefault(note.place_id, []).append(note)
            elif kind == ItemKind.PHOTO:
                photo = _parse_photo(item)
                photos.setdefault(photo.place_id, []).append(photo)
        # Photo IDs are random, so key order means nothing; the first approved photo is the oldest.
        return [
            DisplayEntry(
                display,
                tuple(notes.get(pid, ())),
                tuple(sorted(photos.get(pid, ()), key=lambda photo: (photo.created_at, photo.photo_id))),
            )
            for pid, display in displays.items()
        ]

    def season_entries(self, season: int) -> list[DisplayEntry]:
        """Return every display of a season with its notes and photos (one paginated Query).

        Parameters
        ----------
        season : int
            Season year.

        Returns
        -------
        list of DisplayEntry
            All displays, hidden ones included.
        """
        return self._group(self._query(season_pk(season)), None)

    def display_entry(self, season: int, place_id: str) -> DisplayEntry | None:
        """Return one display with its notes and photos.

        Parameters
        ----------
        season : int
            Season year.
        place_id : str
            Google place ID.

        Returns
        -------
        DisplayEntry or None
            None if the display does not exist in that season.
        """
        entries = self._group(self._query(season_pk(season), display_sk(place_id)), place_id)
        return entries[0] if entries else None

    def get_display(self, season: int, place_id: str) -> Display | None:
        """Return one display without its notes.

        Parameters
        ----------
        season : int
            Season year.
        place_id : str
            Google place ID.

        Returns
        -------
        Display or None
            None if it does not exist.
        """
        response = self._client.get_item(
            TableName=self._table,
            Key={"PK": _s(season_pk(season)), "SK": _s(display_sk(place_id))},
            ConsistentRead=True,
        )
        item = response.get("Item")
        return _parse_display(item) if item else None

    def create_display(self, season: int, display: Display, note: Note | None) -> bool:
        """Create a display, with its first note, unless the place is already in the season.

        Parameters
        ----------
        season : int
            Season year.
        display : Display
            The new display (``note_count`` already counts ``note``).
        note : Note or None
            Optional first note.

        Returns
        -------
        bool
            True if created; False if the display already existed (nothing written).

        Raises
        ------
        botocore.exceptions.ClientError
            For any other DynamoDB failure.
        """
        items: list[TransactWriteItemTypeDef] = [
            {
                "Put": {
                    "TableName": self._table,
                    "Item": _display_item(season, display),
                    "ConditionExpression": ITEM_NOT_EXISTS,
                }
            }
        ]
        if note is not None:
            items.append(
                {
                    "Put": {
                        "TableName": self._table,
                        "Item": _note_item(season, note),
                        "ConditionExpression": ITEM_NOT_EXISTS,
                    }
                }
            )
        try:
            self._client.transact_write_items(TransactItems=items)
        except self._client.exceptions.TransactionCanceledException as exc:
            if _first_cancellation_code(exc) == CONDITION_FAILED:
                logger.info("store.display_exists season=%d place_id=%s", season, display.place_id)
                return False
            raise
        logger.info(
            "store.put op=create_display season=%d place_id=%s with_note=%s",
            season,
            display.place_id,
            note is not None,
        )
        return True

    def add_note(self, season: int, note: Note, max_notes: int) -> AddNoteOutcome:
        """Add a note to a visible display that has room for it, atomically with its count.

        Parameters
        ----------
        season : int
            Season year.
        note : Note
            The note.
        max_notes : int
            Most notes a display may collect.

        Returns
        -------
        AddNoteOutcome
            ``ADDED``, or why it was not added.

        Raises
        ------
        botocore.exceptions.ClientError
            For any other DynamoDB failure.
        """
        items: list[TransactWriteItemTypeDef] = [
            {
                "Update": {
                    "TableName": self._table,
                    "Key": {"PK": _s(season_pk(season)), "SK": _s(display_sk(note.place_id))},
                    "UpdateExpression": "ADD noteCount :one",
                    "ConditionExpression": "attribute_exists(PK) AND #status = :visible AND noteCount < :max",
                    "ExpressionAttributeNames": {"#status": "status"},
                    "ExpressionAttributeValues": {
                        ":one": _n(1),
                        ":visible": _s(Visibility.VISIBLE),
                        ":max": _n(max_notes),
                    },
                }
            },
            {
                "Put": {
                    "TableName": self._table,
                    "Item": _note_item(season, note),
                    "ConditionExpression": ITEM_NOT_EXISTS,
                }
            },
        ]
        try:
            self._client.transact_write_items(TransactItems=items)
        except self._client.exceptions.TransactionCanceledException as exc:
            if _first_cancellation_code(exc) != CONDITION_FAILED:
                raise
            outcome = self._why_note_refused(season, note.place_id)
            logger.info(
                "store.note_refused season=%d place_id=%s outcome=%s", season, note.place_id, outcome
            )
            return outcome
        logger.info(
            "store.put op=add_note season=%d place_id=%s note_id=%s", season, note.place_id, note.note_id
        )
        return AddNoteOutcome.ADDED

    def _why_note_refused(self, season: int, place_id: str) -> AddNoteOutcome:
        """Read the display to explain a failed note condition."""
        display = self.get_display(season, place_id)
        if display is None:
            return AddNoteOutcome.NOT_FOUND
        if display.status is Visibility.HIDDEN:
            return AddNoteOutcome.HIDDEN
        return AddNoteOutcome.LIMIT_REACHED

    # ---------------------------------------------------------------- photos

    def add_pending_photos(
        self,
        season: int,
        place_id: str,
        photos: Sequence[Photo],
        max_photos: int,
        pending_since: datetime,
    ) -> AddPhotosOutcome:
        """Add pending photo items to a visible display that has room for them.

        The display's approved photos, and the pending ones created since ``pending_since`` (whose uploads
        may still arrive), count against ``max_photos``. That count is read first, and the write then
        checks only that the display is still there and visible, so two requests at the same moment could
        pass the limit together. The approval's own condition (fewer than ``max_photos`` approved) is the
        hard limit.

        Parameters
        ----------
        season : int
            Season year.
        place_id : str
            The display's place ID.
        photos : Sequence of Photo
            New ``pending`` photos, each with its ``expires_at``.
        max_photos : int
            Most approved photos a display may hold.
        pending_since : datetime
            Pending photos created before this no longer hold a place: their upload targets have expired,
            so an abandoned or failed upload doesn't block the display until its item expires.

        Returns
        -------
        AddPhotosOutcome
            ``ADDED``, or why nothing was added.

        Raises
        ------
        botocore.exceptions.ClientError
            For any other DynamoDB failure.
        """
        entry = self.display_entry(season, place_id)
        if entry is None:
            return AddPhotosOutcome.NOT_FOUND
        if entry.display.status is not Visibility.VISIBLE:
            return AddPhotosOutcome.HIDDEN
        pending = sum(
            1
            for photo in entry.photos
            if photo.status is PhotoStatus.PENDING and photo.created_at >= pending_since
        )
        if entry.display.photo_count + pending + len(photos) > max_photos:
            logger.info(
                "store.photos_refused season=%d place_id=%s approved=%d pending=%d asked=%d",
                season,
                place_id,
                entry.display.photo_count,
                pending,
                len(photos),
            )
            return AddPhotosOutcome.LIMIT_REACHED
        items: list[TransactWriteItemTypeDef] = [
            {
                "ConditionCheck": {
                    "TableName": self._table,
                    "Key": {"PK": _s(season_pk(season)), "SK": _s(display_sk(place_id))},
                    "ConditionExpression": "attribute_exists(PK) AND #status = :visible",
                    "ExpressionAttributeNames": {"#status": "status"},
                    "ExpressionAttributeValues": {":visible": _s(Visibility.VISIBLE)},
                }
            }
        ]
        items.extend(
            {
                "Put": {
                    "TableName": self._table,
                    "Item": _photo_item(season, photo),
                    "ConditionExpression": ITEM_NOT_EXISTS,
                }
            }
            for photo in photos
        )
        try:
            self._client.transact_write_items(TransactItems=items)
        except self._client.exceptions.TransactionCanceledException as exc:
            if _first_cancellation_code(exc) != CONDITION_FAILED:
                raise
            hidden = self.get_display(season, place_id) is not None
            outcome = AddPhotosOutcome.HIDDEN if hidden else AddPhotosOutcome.NOT_FOUND
            logger.info("store.photos_refused season=%d place_id=%s outcome=%s", season, place_id, outcome)
            return outcome
        logger.info(
            "store.put op=add_pending_photos season=%d place_id=%s photo_ids=%s",
            season,
            place_id,
            ",".join(photo.photo_id for photo in photos),
        )
        return AddPhotosOutcome.ADDED

    def get_photo(self, season: int, place_id: str, photo_id: str) -> Photo | None:
        """Return one photo item (strongly consistent).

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
        Photo or None
            None if there is no such item (never issued, expired or deleted).
        """
        response = self._client.get_item(
            TableName=self._table,
            Key={"PK": _s(season_pk(season)), "SK": _s(photo_sk(place_id, photo_id))},
            ConsistentRead=True,
        )
        item = response.get("Item")
        return _parse_photo(item) if item else None

    @staticmethod
    def _photo_changes(
        to_status: PhotoStatus, caption: str | None, screening: Screening | None
    ) -> tuple[list[str], dict[str, AttributeValueTypeDef]]:
        """Return the SET clauses and values that move a photo to a new status."""
        clauses = ["#status = :to"]
        values: dict[str, AttributeValueTypeDef] = {":to": _s(to_status)}
        if caption is not None:
            clauses.append("caption = :caption")
            values[":caption"] = _s(caption)
        if screening is not None:
            clauses.append("screening = :screening")
            values[":screening"] = _screening_value(screening)
        return clauses, values

    def approve_photo(
        self,
        season: int,
        photo: Photo,
        *,
        from_status: PhotoStatus,
        caption: str | None,
        screening: Screening | None,
        max_photos: int,
    ) -> ApproveOutcome:
        """Approve a photo and count it on its display, in one transaction.

        The photo must still be in ``from_status``, and the display must exist with fewer than
        ``max_photos`` approved photos. The item loses its ``expiresAt``, so it is kept.

        Parameters
        ----------
        season : int
            Season year.
        photo : Photo
            The photo, as read.
        from_status : PhotoStatus
            The status it must still have: ``PENDING`` (processor) or ``REVIEW`` (owner).
        caption : str or None
            Caption to set; None keeps any it has.
        screening : Screening or None
            Screening record to set; None keeps any it has.
        max_photos : int
            Most approved photos a display may hold.

        Returns
        -------
        ApproveOutcome
            ``APPROVED``, or why not (nothing is written then).

        Raises
        ------
        botocore.exceptions.ClientError
            For any other DynamoDB failure.
        """
        clauses, values = self._photo_changes(PhotoStatus.APPROVED, caption, screening)
        values[":from"] = _s(from_status)
        pk = _s(season_pk(season))
        items: list[TransactWriteItemTypeDef] = [
            {
                "Update": {
                    "TableName": self._table,
                    "Key": {"PK": pk, "SK": _s(photo_sk(photo.place_id, photo.photo_id))},
                    "UpdateExpression": "SET " + ", ".join(clauses) + " REMOVE expiresAt",
                    "ConditionExpression": "#status = :from",
                    "ExpressionAttributeNames": {"#status": "status"},
                    "ExpressionAttributeValues": values,
                }
            },
            {
                "Update": {
                    "TableName": self._table,
                    "Key": {"PK": pk, "SK": _s(display_sk(photo.place_id))},
                    "UpdateExpression": "ADD photoCount :one",
                    "ConditionExpression": "attribute_exists(PK) AND photoCount < :max",
                    "ExpressionAttributeValues": {":one": _n(1), ":max": _n(max_photos)},
                }
            },
        ]
        try:
            self._client.transact_write_items(TransactItems=items)
        except self._client.exceptions.TransactionCanceledException as exc:
            codes = _cancellation_codes(exc)
            if CONDITION_FAILED not in codes:
                raise
            if codes[0] == CONDITION_FAILED:
                outcome = ApproveOutcome.NOT_IN_STATE
            elif self.get_display(season, photo.place_id) is None:
                outcome = ApproveOutcome.DISPLAY_MISSING
            else:
                outcome = ApproveOutcome.DISPLAY_FULL
            logger.info(
                "store.approve_refused season=%d place_id=%s photo_id=%s outcome=%s",
                season,
                photo.place_id,
                photo.photo_id,
                outcome,
            )
            return outcome
        logger.info(
            "store.status op=approve_photo season=%d place_id=%s photo_id=%s from=%s to=%s",
            season,
            photo.place_id,
            photo.photo_id,
            from_status,
            PhotoStatus.APPROVED,
        )
        return ApproveOutcome.APPROVED

    def close_photo(
        self,
        season: int,
        photo: Photo,
        *,
        from_status: PhotoStatus,
        to_status: PhotoStatus,
        caption: str | None,
        screening: Screening | None,
        expires_at: int | None,
    ) -> bool:
        """Move a photo to ``rejected`` or ``review``, if it is still in ``from_status``.

        Parameters
        ----------
        season : int
            Season year.
        photo : Photo
            The photo, as read.
        from_status : PhotoStatus
            The status it must still have.
        to_status : PhotoStatus
            ``REJECTED`` or ``REVIEW``.
        caption : str or None
            Suggested caption to keep for the owner; None keeps any it has.
        screening : Screening or None
            Screening record to set; None keeps any it has.
        expires_at : int or None
            Epoch seconds for TTL (rejected photos); None removes any (review photos are kept).

        Returns
        -------
        bool
            False if the photo was no longer in ``from_status`` (nothing written).

        Raises
        ------
        ValueError
            If ``to_status`` is not ``REJECTED`` or ``REVIEW``.
        botocore.exceptions.ClientError
            For any other DynamoDB failure.
        """
        if to_status not in (PhotoStatus.REJECTED, PhotoStatus.REVIEW):
            raise ValueError(f"close_photo cannot move a photo to {to_status}")
        clauses, values = self._photo_changes(to_status, caption, screening)
        values[":from"] = _s(from_status)
        if expires_at is not None:
            clauses.append("expiresAt = :expires")
            values[":expires"] = _n(expires_at)
            expression = "SET " + ", ".join(clauses)
        else:
            expression = "SET " + ", ".join(clauses) + " REMOVE expiresAt"
        request: UpdateItemInputTypeDef = {
            "TableName": self._table,
            "Key": {"PK": _s(season_pk(season)), "SK": _s(photo_sk(photo.place_id, photo.photo_id))},
            "UpdateExpression": expression,
            "ConditionExpression": "#status = :from",
            "ExpressionAttributeNames": {"#status": "status"},
            "ExpressionAttributeValues": values,
        }
        try:
            self._client.update_item(**request)
        except self._client.exceptions.ConditionalCheckFailedException:
            logger.info(
                "store.photo_changed season=%d place_id=%s photo_id=%s expected=%s",
                season,
                photo.place_id,
                photo.photo_id,
                from_status,
            )
            return False
        logger.info(
            "store.status op=close_photo season=%d place_id=%s photo_id=%s from=%s to=%s",
            season,
            photo.place_id,
            photo.photo_id,
            from_status,
            to_status,
        )
        return True

    def photos_with_status(self, season: int, status: PhotoStatus) -> list[Photo]:
        """Return a season's photos in one status, oldest first.

        Parameters
        ----------
        season : int
            Season year.
        status : PhotoStatus
            The status, for example ``REVIEW`` for the owner's queue.

        Returns
        -------
        list of Photo
            The photos.
        """
        items = self._query(
            season_pk(season),
            DISPLAY_PREFIX,
            filter_expression="#kind = :photo AND #status = :status",
            names={"#kind": "kind", "#status": "status"},
            values={":photo": _s(ItemKind.PHOTO), ":status": _s(status)},
        )
        return sorted((_parse_photo(item) for item in items), key=lambda photo: photo.created_at)

    def delete_photo(self, season: int, photo: Photo) -> bool:
        """Delete a photo item; an approved one also comes off its display's count, atomically.

        Parameters
        ----------
        season : int
            Season year.
        photo : Photo
            The photo, as read; it must not have changed status since.

        Returns
        -------
        bool
            False if the photo is gone or changed status meanwhile (nothing written).

        Raises
        ------
        botocore.exceptions.ClientError
            For any other DynamoDB failure.
        """
        pk = _s(season_pk(season))
        delete: TransactWriteItemTypeDef = {
            "Delete": {
                "TableName": self._table,
                "Key": {"PK": pk, "SK": _s(photo_sk(photo.place_id, photo.photo_id))},
                "ConditionExpression": "#status = :status",
                "ExpressionAttributeNames": {"#status": "status"},
                "ExpressionAttributeValues": {":status": _s(photo.status)},
            }
        }
        items = [delete]
        display_exists = self.get_display(season, photo.place_id) is not None
        if photo.status is PhotoStatus.APPROVED and display_exists:
            items.append(
                {
                    "Update": {
                        "TableName": self._table,
                        "Key": {"PK": pk, "SK": _s(display_sk(photo.place_id))},
                        "UpdateExpression": "ADD photoCount :minus_one",
                        "ConditionExpression": "attribute_exists(PK) AND photoCount > :zero",
                        "ExpressionAttributeValues": {":minus_one": _n(-1), ":zero": _n(0)},
                    }
                }
            )
        try:
            self._client.transact_write_items(TransactItems=items)
        except self._client.exceptions.TransactionCanceledException as exc:
            if CONDITION_FAILED in _cancellation_codes(exc):
                return False
            raise
        logger.info(
            "store.delete op=delete_photo season=%d place_id=%s photo_id=%s status=%s",
            season,
            photo.place_id,
            photo.photo_id,
            photo.status,
        )
        return True

    # ---------------------------------------------------------------- reports

    def put_report(self, report: Report) -> None:
        """Store a report.

        Parameters
        ----------
        report : Report
            The report.
        """
        self._client.put_item(TableName=self._table, Item=_report_item(report))
        logger.info(
            "store.put op=report season=%d report_id=%s place_id=%s",
            report.season,
            report.report_id,
            report.place_id,
        )

    def reports(self, season: int) -> list[Report]:
        """Return a season's reports, oldest first.

        Parameters
        ----------
        season : int
            Season year.

        Returns
        -------
        list of Report
            The reports.
        """
        return [_parse_report(season, item) for item in self._query(reports_pk(season))]

    def resolve_report(self, season: int, report_id: str) -> bool:
        """Mark a report as dealt with.

        Parameters
        ----------
        season : int
            Season the report was made in.
        report_id : str
            The report's ID.

        Returns
        -------
        bool
            False if the report does not exist.

        Raises
        ------
        botocore.exceptions.ClientError
            For any other DynamoDB failure.
        """
        try:
            self._client.update_item(
                TableName=self._table,
                Key={"PK": _s(reports_pk(season)), "SK": _s(report_id)},
                UpdateExpression="SET resolved = :true",
                ConditionExpression=ITEM_EXISTS,
                ExpressionAttributeValues={":true": {"BOOL": True}},
            )
        except self._client.exceptions.ConditionalCheckFailedException:
            return False
        logger.info("store.update op=resolve_report season=%d report_id=%s", season, report_id)
        return True

    def set_status(self, season: int, sort_key: str, status: Visibility) -> bool:
        """Show or hide a display or note.

        Parameters
        ----------
        season : int
            Season year.
        sort_key : str
            ``display_sk(...)`` or ``note_sk(...)``.
        status : Visibility
            New status.

        Returns
        -------
        bool
            False if the item does not exist.

        Raises
        ------
        botocore.exceptions.ClientError
            For any other DynamoDB failure.
        """
        try:
            response = self._client.update_item(
                TableName=self._table,
                Key={"PK": _s(season_pk(season)), "SK": _s(sort_key)},
                UpdateExpression="SET #status = :status",
                ConditionExpression="attribute_exists(PK)",
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={":status": _s(status)},
                ReturnValues="UPDATED_OLD",
            )
        except self._client.exceptions.ConditionalCheckFailedException:
            return False
        old = response.get("Attributes", {}).get("status", {}).get("S")
        logger.info("store.status season=%d sk=%s from=%s to=%s", season, sort_key, old, status)
        return True

    def stale_displays(self, season: int, fetched_before: datetime) -> list[Display]:
        """Return a season's displays whose coordinates were fetched before a moment, hidden ones included.

        One Query on the season's display keys; notes share the key prefix, so the filter drops them, along
        with displays that have no coordinates.

        Parameters
        ----------
        season : int
            Season year.
        fetched_before : datetime
            Coordinates fetched before this moment are stale.

        Returns
        -------
        list of Display
            The stale displays, in key order.

        Raises
        ------
        StoreDataError
            If a stored display is malformed.
        botocore.exceptions.ClientError
            On a DynamoDB error.
        """
        items = self._query(
            season_pk(season),
            DISPLAY_PREFIX,
            filter_expression="#kind = :display AND geocodedAt < :cutoff",
            names={"#kind": "kind"},
            values={":display": _s(ItemKind.DISPLAY), ":cutoff": _s(iso_utc(fetched_before))},
        )
        return [_parse_display(item) for item in items]

    def update_coordinates(self, season: int, place_id: str, coords: Coordinates, previous: datetime) -> bool:
        """Replace a display's coordinates, unless they changed since they were read.

        Parameters
        ----------
        season : int
            Season year.
        place_id : str
            The display's place ID.
        coords : Coordinates
            The new coordinates.
        previous : datetime
            ``geocoded_at`` of the coordinates being replaced.

        Returns
        -------
        bool
            False if the display was deleted, retired or refreshed in the meantime (nothing written).

        Raises
        ------
        botocore.exceptions.ClientError
            For any other DynamoDB failure.
        """
        try:
            self._client.update_item(
                TableName=self._table,
                Key={"PK": _s(season_pk(season)), "SK": _s(display_sk(place_id))},
                UpdateExpression="SET lat = :lat, lng = :lng, geocodedAt = :at",
                ConditionExpression="geocodedAt = :previous",
                ExpressionAttributeValues={
                    ":lat": _n(coords.lat),
                    ":lng": _n(coords.lng),
                    ":at": _s(iso_utc(coords.geocoded_at)),
                    ":previous": _s(iso_utc(previous)),
                },
            )
        except self._client.exceptions.ConditionalCheckFailedException:
            logger.info("store.coords_changed season=%d place_id=%s", season, place_id)
            return False
        logger.info("store.update op=update_coordinates season=%d place_id=%s", season, place_id)
        return True

    def retire_display(self, season: int, place_id: str, previous: datetime) -> bool:
        """Hide a display whose place ID Google retired, and remove the coordinates it can no longer refresh.

        Parameters
        ----------
        season : int
            Season year.
        place_id : str
            The retired place ID.
        previous : datetime
            ``geocoded_at`` of the coordinates being removed.

        Returns
        -------
        bool
            False if the display was deleted, retired or refreshed in the meantime (nothing written).

        Raises
        ------
        botocore.exceptions.ClientError
            For any other DynamoDB failure.
        """
        try:
            response = self._client.update_item(
                TableName=self._table,
                Key={"PK": _s(season_pk(season)), "SK": _s(display_sk(place_id))},
                UpdateExpression="SET #status = :hidden REMOVE " + ", ".join(COORDINATE_ATTRIBUTES),
                ConditionExpression="geocodedAt = :previous",
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={
                    ":hidden": _s(Visibility.HIDDEN),
                    ":previous": _s(iso_utc(previous)),
                },
                ReturnValues="UPDATED_OLD",
            )
        except self._client.exceptions.ConditionalCheckFailedException:
            logger.info("store.coords_changed season=%d place_id=%s", season, place_id)
            return False
        old = response.get("Attributes", {}).get("status", {}).get("S")
        logger.info(
            "store.status op=retire_display season=%d place_id=%s from=%s to=%s coords=removed",
            season,
            place_id,
            old,
            Visibility.HIDDEN,
        )
        return True

    def delete_display(self, season: int, place_id: str) -> int:
        """Delete a display and everything stored under it (its notes and photo items, not their files).

        Parameters
        ----------
        season : int
            Season year.
        place_id : str
            The display's place ID.

        Returns
        -------
        int
            Items deleted; 0 if there was no such display.

        Raises
        ------
        botocore.exceptions.ClientError
            On a DynamoDB error; whatever was already deleted stays deleted, and the display goes last.
        """
        pk = season_pk(season)
        sort_keys = [
            _get_s(item, "SK")
            for item in self._query(pk, display_sk(place_id))
            if _get_opt_s(item, "placeId") == place_id
        ]
        # Children first: if a call fails part way, the display is still there to delete again.
        for sort_key in sorted(sort_keys, key=len, reverse=True):
            self._client.delete_item(TableName=self._table, Key={"PK": _s(pk), "SK": _s(sort_key)})
            logger.info("store.delete season=%d sk=%s", season, sort_key)
        return len(sort_keys)

    def delete_note(self, season: int, place_id: str, note_id: str) -> bool:
        """Delete a note and take it off its display's count, atomically.

        Parameters
        ----------
        season : int
            Season year.
        place_id : str
            The display's place ID.
        note_id : str
            The note's ID.

        Returns
        -------
        bool
            False if the note or its display does not exist (nothing written).

        Raises
        ------
        botocore.exceptions.ClientError
            For any other DynamoDB failure.
        """
        pk = _s(season_pk(season))
        items: list[TransactWriteItemTypeDef] = [
            {
                "Delete": {
                    "TableName": self._table,
                    "Key": {"PK": pk, "SK": _s(note_sk(place_id, note_id))},
                    "ConditionExpression": ITEM_EXISTS,
                }
            },
            {
                "Update": {
                    "TableName": self._table,
                    "Key": {"PK": pk, "SK": _s(display_sk(place_id))},
                    "UpdateExpression": "ADD noteCount :minus_one",
                    "ConditionExpression": ITEM_EXISTS,
                    "ExpressionAttributeValues": {":minus_one": _n(-1)},
                }
            },
        ]
        try:
            self._client.transact_write_items(TransactItems=items)
        except self._client.exceptions.TransactionCanceledException as exc:
            if CONDITION_FAILED in _cancellation_codes(exc):
                return False
            raise
        logger.info("store.delete op=delete_note season=%d place_id=%s note_id=%s", season, place_id, note_id)
        return True

    def put_block(self, block: Block) -> None:
        """Block a client from every write (replacing any earlier block of it).

        Parameters
        ----------
        block : Block
            The block.
        """
        self._client.put_item(TableName=self._table, Item=_block_item(block))
        logger.info("store.put op=block client=%s", block.client_hash)

    def delete_block(self, client_hash: str) -> bool:
        """Remove a client's block.

        Parameters
        ----------
        client_hash : str
            Hashed client IP.

        Returns
        -------
        bool
            False if the client was not blocked.

        Raises
        ------
        botocore.exceptions.ClientError
            For any other DynamoDB failure.
        """
        try:
            self._client.delete_item(
                TableName=self._table,
                Key={"PK": _s(BLOCKS_PK), "SK": _s(client_hash)},
                ConditionExpression=ITEM_EXISTS,
            )
        except self._client.exceptions.ConditionalCheckFailedException:
            return False
        logger.info("store.delete op=unblock client=%s", client_hash)
        return True

    def is_blocked(self, client_hash: str) -> bool:
        """Return whether a client is blocked.

        Parameters
        ----------
        client_hash : str
            Hashed client IP.

        Returns
        -------
        bool
            True if the owner blocked it.
        """
        response = self._client.get_item(
            TableName=self._table,
            Key={"PK": _s(BLOCKS_PK), "SK": _s(client_hash)},
            ProjectionExpression="PK",
        )
        return "Item" in response

    def blocks(self) -> list[Block]:
        """Return every blocked client, by client hash.

        Returns
        -------
        list of Block
            The blocks.
        """
        return [_parse_block(item) for item in self._query(BLOCKS_PK)]

    def increment_counter(self, pk: str, sk: str, expires_at: int, amount: int = 1) -> int:
        """Add to a counter item and return the new count.

        Parameters
        ----------
        pk, sk : str
            The counter's key.
        expires_at : int
            Epoch seconds when DynamoDB TTL may delete the counter.
        amount : int, optional
            How much to add; 1 by default.

        Returns
        -------
        int
            The count after this increment.
        """
        response = self._client.update_item(
            TableName=self._table,
            Key={"PK": _s(pk), "SK": _s(sk)},
            UpdateExpression="ADD #count :amount SET expiresAt = if_not_exists(expiresAt, :expires)",
            ExpressionAttributeNames={"#count": "count"},
            ExpressionAttributeValues={":amount": _n(amount), ":expires": _n(expires_at)},
            ReturnValues="UPDATED_NEW",
        )
        return int(_get_n(response.get("Attributes", {}), "count"))
