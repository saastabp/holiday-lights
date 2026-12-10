"""Owner moderation CLI: reports, displays, notes, photos and the block list (PLAN §7.4).

Run it through ``scripts/moderate`` from the repository root, for example::

    scripts/moderate --stage prod reports
    scripts/moderate --stage prod show <placeId>
    scripts/moderate --stage prod show 'https://kauaiholidaylights.com/?d=<placeId>'
    scripts/moderate --stage prod delete photo 'https://kauaiholidaylights.com/photos/<…>/<photoId>.jpg'
    scripts/moderate --stage prod hide note <placeId> <noteId>
    scripts/moderate --stage prod recent --days 30
    scripts/moderate --stage prod find reindeer
    scripts/moderate --stage prod notes
    scripts/moderate --stage prod photos
    scripts/moderate --stage prod approve <placeId> <photoId> --caption "Rooftop reindeer"
    scripts/moderate --stage prod delete display <placeId>
    scripts/moderate --stage prod block <clientHash> --reason "spam notes"
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import shlex
import sys
import unicodedata
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

import boto3

from holiday_lights.config import load_shared_settings
from holiday_lights.images import ImageRejectedError, process_photo
from holiday_lights.media import (
    S3_CLIENT_CONFIG,
    MediaBucket,
    ObjectMissingError,
    ObjectTooLargeError,
    photo_keys,
    public_path,
)
from holiday_lights.photo_publish import publish_photo
from holiday_lights.rate_limit import CLIENT_HASH_HEX_CHARS
from holiday_lights.screening import CAPTION_MAX_CHARS
from holiday_lights.screening_outcomes import Decision
from holiday_lights.season import season_for
from holiday_lights.site_links import MAP_PLACE_PARAM, SiteLinkError, SiteTarget, parse_site_link
from holiday_lights.store import (
    REJECTED_PHOTO_KEEP_DAYS,
    ApproveOutcome,
    Block,
    Display,
    Note,
    Photo,
    PhotoStatus,
    Store,
    Visibility,
    display_sk,
    iso_utc,
    note_sk,
)
from holiday_lights.validation import normalize_text
from scripts.moderate_listing import DISPLAY, NOTE, PHOTO, Listing, Post

if TYPE_CHECKING:
    from mypy_boto3_cloudfront import CloudFrontClient

logger = logging.getLogger("moderate")

REPO_ROOT = Path(__file__).resolve().parents[2]
PARAMS_DIR = REPO_ROOT / "infra" / "params"
DEFAULT_PROFILE = "living"
TABLE_OUTPUT = "TableName"
MEDIA_BUCKET_OUTPUT = "MediaBucketName"
DISTRIBUTION_OUTPUT = "DistributionId"
SITE_URL_OUTPUT = "SiteUrl"
STACK_OUTPUTS = (TABLE_OUTPUT, MEDIA_BUCKET_OUTPUT, DISTRIBUTION_OUTPUT, SITE_URL_OUTPUT)
STAGES = ("dev", "prod")
HIDE_TARGETS = (DISPLAY, NOTE)
DELETE_TARGETS = (DISPLAY, NOTE, PHOTO)
# Commands whose first ID may be a link copied from the site, besides `show`.
LINKED_ID_COMMANDS = ("hide", "unhide", "delete")
# An argument holding this is a link, not an ID (place, note and photo IDs never contain it).
LINK_MARK = "://"
# `recent` looks back a week unless --days says otherwise.
RECENT_DEFAULT_DAYS = 7
# Photos `recent` leaves out unless --all: not processed yet, or refused by screening and about to expire.
RECENT_SKIPPED_PHOTO_STATUSES = frozenset({PhotoStatus.PENDING, PhotoStatus.REJECTED})
# The ʻokina and the marks typed in its place. `find` ignores them, as it ignores case and the kahakō, so
# "kapaa" finds "Kapaʻa" and "Kapa'a".
OKINA_MARKS = frozenset("ʻʼ‘’'`")
CLIENT_HASH_PATTERN = re.compile(rf"[0-9a-f]{{{CLIENT_HASH_HEX_CHARS}}}")
CONFIRM_ANSWERS = ("y", "yes")
# A note's or photo's key needs the display's place ID and its own ID.
CHILD_ID_ARGS = 2


class CliError(Exception):
    """A problem to report to the owner without a traceback."""


class PathInvalidator(Protocol):
    """Removes paths from the CDN's cache; ``CloudFrontInvalidator`` implements it."""

    def invalidate(self, paths: Sequence[str]) -> str:
        """Request an invalidation and return its ID."""
        ...


class CloudFrontInvalidator:
    """Invalidates paths on the stage's CloudFront distribution.

    Parameters
    ----------
    client : CloudFrontClient
        CloudFront client.
    distribution_id : str
        The distribution.
    """

    def __init__(self, client: CloudFrontClient, distribution_id: str) -> None:
        self._client = client
        self._distribution_id = distribution_id

    def invalidate(self, paths: Sequence[str]) -> str:
        """Request an invalidation of some paths.

        Parameters
        ----------
        paths : Sequence of str
            Site paths, each starting with ``/``.

        Returns
        -------
        str
            The invalidation's ID.
        """
        response = self._client.create_invalidation(
            DistributionId=self._distribution_id,
            InvalidationBatch={
                "Paths": {"Quantity": len(paths), "Items": list(paths)},
                "CallerReference": str(uuid.uuid4()),
            },
        )
        return response["Invalidation"]["Id"]


@dataclass(frozen=True)
class Backends:
    """What the commands work on: the stage's table, media bucket, CDN and site (moto and fakes in tests).

    Parameters
    ----------
    store : Store
        Table access.
    media : MediaBucket
        The media bucket.
    cdn : PathInvalidator
        Removes deleted photos from CloudFront's cache.
    site_url : str
        The stage's site origin: links pasted in place of IDs must be to it, and printed links point at it.
    """

    store: Store
    media: MediaBucket
    cdn: PathInvalidator
    site_url: str


def _out(line: str) -> None:
    """Write one line of results to stdout."""
    sys.stdout.write(f"{line}\n")


def _stage_params(stage: str) -> dict[str, object]:
    """Read infra/params/<stage>.json."""
    path = PARAMS_DIR / f"{stage}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CliError(f"cannot read {path}") from exc
    if not isinstance(data, dict):
        raise CliError(f"{path} must hold a JSON object")
    return data


def _connect(stage: str, profile: str) -> Backends:
    """Find the stage's table, media bucket, distribution and site from its stack outputs."""
    params = _stage_params(stage)
    region = params.get("awsRegion")
    stack = params.get("stackName")
    if not isinstance(region, str) or not isinstance(stack, str):
        raise CliError(f"infra/params/{stage}.json needs awsRegion and stackName")
    session = boto3.session.Session(profile_name=profile, region_name=region)
    stacks = session.client("cloudformation").describe_stacks(StackName=stack)["Stacks"]
    outputs = {o.get("OutputKey"): o.get("OutputValue") for o in stacks[0].get("Outputs", [])}
    names = {key: outputs.get(key) for key in STACK_OUTPUTS}
    missing = [key for key, value in names.items() if not value]
    if missing:
        raise CliError(f"stack {stack} has no {', '.join(missing)} output; deploy it first")
    return Backends(
        store=Store(session.client("dynamodb"), str(names[TABLE_OUTPUT])),
        media=MediaBucket(session.client("s3", config=S3_CLIENT_CONFIG), str(names[MEDIA_BUCKET_OUTPUT])),
        cdn=CloudFrontInvalidator(session.client("cloudfront"), str(names[DISTRIBUTION_OUTPUT])),
        site_url=str(names[SITE_URL_OUTPUT]),
    )


def _current_season(now: datetime) -> int:
    """Return the season at a time, by the shared settings' season rule."""
    season = load_shared_settings().season
    return season_for(now, season.timezone, season.start_month)


def _is_link(value: str) -> bool:
    """Return whether an argument is a link rather than an ID."""
    return LINK_MARK in value


def _parse_link(value: str, site_url: str) -> SiteTarget:
    """Read a link copied from the stage's site, or raise CliError."""
    try:
        return parse_site_link(value, site_url)
    except SiteLinkError as exc:
        raise CliError(str(exc)) from exc


def _resolve_link(args: argparse.Namespace, site_url: str) -> tuple[argparse.Namespace, int | None]:
    """Replace a site link among the arguments with the IDs it names, and return the season it names.

    ``show`` takes a map or a photo link. ``hide``, ``unhide`` and ``delete`` of a display or note take a map
    link in place of the place ID; ``delete photo`` takes a photo link on its own. A photo link where a
    display is meant is refused, so pasting the wrong link can't delete a whole display.
    """
    if args.command == "show":
        if not _is_link(args.place_id):
            return args, None
        target = _parse_link(args.place_id, site_url)
        return argparse.Namespace(**(vars(args) | {"place_id": target.place_id})), target.season
    if args.command not in LINKED_ID_COMMANDS or not _is_link(args.ids[0]):
        return args, None
    target = _parse_link(args.ids[0], site_url)
    if args.target == PHOTO:
        if target.photo_id is None or len(args.ids) != 1:
            raise CliError("delete photo takes a photo link on its own, or <placeId> <photoId>")
        ids = [target.place_id, target.photo_id]
    elif target.photo_id is not None:
        map_shape = f"…/?{MAP_PLACE_PARAM}=<placeId>"
        raise CliError(f"that is a photo link; a {args.target} needs a map link ({map_shape}) or place ID")
    else:
        ids = [target.place_id, *args.ids[1:]]
    return argparse.Namespace(**(vars(args) | {"ids": ids})), target.season


def _season(explicit: int | None, from_link: int | None, current: int) -> int:
    """Return the season to act on: the link's, else ``--season``, else the current one."""
    if from_link is None:
        return explicit if explicit is not None else current
    if explicit is not None and explicit != from_link:
        raise CliError(f"the link is for season {from_link}, but --season says {explicit}")
    return from_link


def _check_ids(target: str, ids: Sequence[str]) -> None:
    """Check the IDs given for a target: ``<placeId>`` for a display, else ``<placeId> <id>``."""
    if target == DISPLAY:
        if len(ids) != 1:
            raise CliError("display needs exactly one argument: <placeId>")
    elif len(ids) != CHILD_ID_ARGS:
        raise CliError(f"{target} needs two arguments: <placeId> <{target}Id>")


def _target_key(target: str, ids: Sequence[str]) -> str:
    """Return the sort key of a display (``<placeId>``) or a note (``<placeId> <noteId>``)."""
    _check_ids(target, ids)
    return display_sk(ids[0]) if target == DISPLAY else note_sk(ids[0], ids[1])


def _client_hash(value: str) -> str:
    """Check a client hash as shown by ``show`` and ``reports``."""
    if not CLIENT_HASH_PATTERN.fullmatch(value):
        raise CliError(f"a client hash is {CLIENT_HASH_HEX_CHARS} lowercase hex characters, as `show` prints")
    return value


def _confirm(question: str, assume_yes: bool) -> None:
    """Ask before something that cannot be undone, unless ``--yes`` was given."""
    if assume_yes:
        return
    if input(f"{question} [y/N] ").strip().lower() not in CONFIRM_ANSWERS:
        raise CliError("cancelled; nothing was changed")


def _photo(store: Store, season: int, place_id: str, photo_id: str) -> Photo:
    """Read a photo item, or raise CliError."""
    photo = store.get_photo(season, place_id, photo_id)
    if photo is None:
        raise CliError(f"no photo {photo_id} on display {place_id} in season {season}")
    return photo


def _photo_in_review(store: Store, season: int, place_id: str, photo_id: str) -> Photo:
    """Read a photo that is waiting for review, or raise CliError."""
    photo = _photo(store, season, place_id, photo_id)
    if photo.status is not PhotoStatus.REVIEW:
        raise CliError(f"photo {photo_id} is {photo.status}, not waiting for review")
    return photo


def _remove_photo_files(backends: Backends, season: int, photos: Sequence[Photo]) -> None:
    """Delete photos' S3 objects, and invalidate the published ones' CloudFront paths."""
    published: list[str] = []
    for photo in photos:
        keys = photo_keys(season, photo.place_id, photo.photo_id)
        backends.media.delete(keys.full, keys.thumb, keys.review, keys.upload)
        if photo.status is PhotoStatus.APPROVED:
            published.extend((public_path(keys.full), public_path(keys.thumb)))
    if published:
        invalidation = backends.cdn.invalidate(published)
        _out(f"CloudFront invalidation {invalidation} requested for {len(published)} paths.")


# ---------------------------------------------------------------- commands


def list_reports(store: Store, season: int, show_all: bool) -> None:
    """Print reports, unresolved only unless asked for all.

    Parameters
    ----------
    store : Store
        Table access.
    season : int
        Season year.
    show_all : bool
        Include resolved reports.
    """
    reports = [r for r in store.reports(season) if show_all or not r.resolved]
    if not reports:
        _out(f"No {'' if show_all else 'open '}reports for season {season}.")
        return
    for report in reports:
        target = f"{report.target_type} {report.target_id or ''}".rstrip()
        state = "resolved" if report.resolved else "open"
        _out(f"{report.report_id}  {state:<8} {report.reason:<15} {target}")
        _out(f"    place={report.place_id}  reporter={report.client_hash}")
        if report.details:
            _out(f"    {report.details}")


def resolve_report(store: Store, season: int, report_id: str) -> None:
    """Mark a report as dealt with, so ``reports`` stops listing it.

    Parameters
    ----------
    store : Store
        Table access.
    season : int
        Season the report was made in.
    report_id : str
        The report's ID, as ``reports`` prints it.

    Raises
    ------
    CliError
        If there is no such report.
    """
    if not store.resolve_report(season, report_id):
        raise CliError(f"no report {report_id} in season {season}")
    _out(f"Report {report_id} resolved.")


def show_display(store: Store, listing: Listing, place_id: str) -> None:
    """Print a display with all its notes and photos, hidden and unapproved ones included, and their authors.

    Under the display and each note and photo come its links and the commands that apply to it, ready to
    paste.

    Parameters
    ----------
    store : Store
        Table access.
    listing : Listing
        Prints for the stage and season.
    place_id : str
        The display's place ID.

    Raises
    ------
    CliError
        If there is no such display.
    """
    entry = store.display_entry(listing.season, place_id)
    if entry is None:
        raise CliError(f"no display {place_id} in season {listing.season}")
    listing.display_entry(entry)


def list_review_photos(store: Store, listing: Listing) -> None:
    """Print the photos waiting for review, each with a temporary link and the commands that apply to it.

    Parameters
    ----------
    store : Store
        Table access.
    listing : Listing
        Prints for the stage and season.
    """
    photos = store.photos_with_status(listing.season, PhotoStatus.REVIEW)
    if not photos:
        _out(f"No photos waiting for review in season {listing.season}.")
        return
    _out('Add --caption "…" to approve with your own caption; otherwise the suggested one, if any, is used.')
    for photo in photos:
        listing.review_photo(photo)


def list_held_notes(store: Store, listing: Listing) -> None:
    """Print the notes screening held for review, oldest first, with Claude's verdict and the commands.

    A held note is hidden with a ``review`` screening record (PLAN §7.5). One the owner hid, which has no
    such record, is not listed, and one published with ``unhide`` drops off the list; if it is hidden again
    later, its record brings it back.

    Parameters
    ----------
    store : Store
        Table access.
    listing : Listing
        Prints for the stage and season.
    """
    held = [
        (entry.display, note)
        for entry in store.season_entries(listing.season)
        for note in entry.notes
        if note.status is Visibility.HIDDEN
        and note.screening is not None
        and note.screening.decision == Decision.REVIEW
    ]
    if not held:
        _out(f"No notes held for review in season {listing.season}.")
        return
    _out("Publish one with unhide, or delete it.")
    for display, note in sorted(held, key=lambda pair: pair[1].created_at):
        listing.held_note(display, note)


def _season_posts(store: Store, season: int) -> list[tuple[Display, Post]]:
    """Return every note and photo of a season, each with its display, newest first."""
    posts: list[tuple[Display, Post]] = []
    for entry in store.season_entries(season):
        posts.extend((entry.display, note) for note in entry.notes)
        posts.extend((entry.display, photo) for photo in entry.photos)
    return sorted(posts, key=lambda pair: pair[1].created_at, reverse=True)


def _counted(posts: Sequence[tuple[Display, Post]]) -> str:
    """Return how many notes and photos there are, in words."""
    notes = sum(1 for _, post in posts if isinstance(post, Note))
    return f"{notes} notes and {len(posts) - notes} photos"


def _listed_without_all(post: Post) -> bool:
    """Return whether ``recent`` lists a note or photo when ``--all`` isn't given."""
    return isinstance(post, Note) or post.status not in RECENT_SKIPPED_PHOTO_STATUSES


def list_recent(store: Store, listing: Listing, days: int, include_all: bool, now: datetime) -> None:
    """Print the notes and photos added in the last days, newest first, with their links and commands.

    Notes are listed whether shown or hidden; photos still being processed or rejected by screening only
    with ``include_all``.

    Parameters
    ----------
    store : Store
        Table access.
    listing : Listing
        Prints for the stage and season; only that season's notes and photos are looked at.
    days : int
        How many days back to look.
    include_all : bool
        Also list pending and rejected photos.
    now : datetime
        The current time.
    """
    since = now - timedelta(days=days)
    posts = [
        (display, post)
        for display, post in _season_posts(store, listing.season)
        if post.created_at >= since and (include_all or _listed_without_all(post))
    ]
    _out(f"Season {listing.season}: {_counted(posts)} added in the last {days} days, newest first.")
    listing.posts(posts)


def _search_form(text: str) -> str:
    """Return text as ``find`` compares it: case folded, without accents, kahakō or ʻokina."""
    decomposed = unicodedata.normalize("NFKD", normalize_text(text).casefold())
    return "".join(char for char in decomposed if not unicodedata.combining(char) and char not in OKINA_MARKS)


def _has_every(post: Post, terms: Sequence[str]) -> bool:
    """Return whether a note's text or a photo's caption contains every search term."""
    text = _search_form(post.text if isinstance(post, Note) else post.caption or "")
    return all(term in text for term in terms)


def find_posts(store: Store, listing: Listing, words: Sequence[str]) -> None:
    """Print the season's notes and photos whose text or caption has every word, newest first.

    Case, accents, the kahakō and the ʻokina are ignored, so ``kapaa`` finds "Kapaʻa" and ``lihue`` finds
    "Līhuʻe". Every status is included: hidden notes, and photos in review with the caption Claude
    suggested.

    Parameters
    ----------
    store : Store
        Table access.
    listing : Listing
        Prints for the stage and season; only that season's notes and photos are looked at.
    words : Sequence of str
        What to look for. Each must appear somewhere in the text; a quoted phrase must appear as given.

    Raises
    ------
    CliError
        If every word is blank once case, accents and ʻokina are set aside.
    """
    terms = [term for term in (_search_form(word) for word in words) if term]
    if not terms:
        raise CliError("give at least one word to look for")
    posts = [pair for pair in _season_posts(store, listing.season) if _has_every(pair[1], terms)]
    _out(f"Season {listing.season}: {_counted(posts)} contain {shlex.join(words)}, newest first.")
    listing.posts(posts)


def _caption(value: str | None, fallback: str | None) -> str | None:
    """Return the caption to publish: the owner's, else the suggested one; checked for length."""
    caption = normalize_text(value) if value is not None else fallback
    if caption is not None and len(caption) > CAPTION_MAX_CHARS:
        raise CliError(f"a caption is at most {CAPTION_MAX_CHARS} characters")
    return caption or None


def approve_photo(backends: Backends, season: int, place_id: str, photo_id: str, caption: str | None) -> None:
    """Publish a photo that is waiting for review.

    The review copy is the original upload, so it is re-encoded here exactly as the processor would,
    which also removes its metadata.

    Parameters
    ----------
    backends : Backends
        Table and media bucket.
    season : int
        Season year.
    place_id : str
        The display's place ID.
    photo_id : str
        The photo's ID.
    caption : str or None
        Caption to show; None uses the one Claude suggested, if any.

    Raises
    ------
    CliError
        If the photo isn't waiting for review, its review copy has expired, it can't be decoded, or the
        display is full or gone.
    """
    store, media = backends.store, backends.media
    photo = _photo_in_review(store, season, place_id, photo_id)
    published_caption = _caption(caption, photo.caption)
    limits = load_shared_settings().limits
    keys = photo_keys(season, place_id, photo_id)
    try:
        processed = process_photo(
            media.read(keys.review, limits.photo_max_bytes), limits.photo_max_bytes, limits.photo_max_edge_px
        )
    except ObjectMissingError as exc:
        raise CliError("its review copy is gone (review copies expire); reject it instead") from exc
    except (ObjectTooLargeError, ImageRejectedError) as exc:
        raise CliError(f"the photo can't be published ({exc}); reject it instead") from exc
    outcome = publish_photo(
        store,
        media,
        season,
        photo,
        processed,
        from_status=PhotoStatus.REVIEW,
        caption=published_caption,
        screening=None,
        max_photos=limits.approved_photos_per_display,
    )
    if outcome is ApproveOutcome.DISPLAY_FULL:
        raise CliError(f"display {place_id} already has {limits.approved_photos_per_display} photos")
    if outcome is ApproveOutcome.DISPLAY_MISSING:
        raise CliError(f"display {place_id} was deleted; reject the photo instead")
    if outcome is not ApproveOutcome.APPROVED:
        raise CliError(f"photo {photo_id} changed while it was being approved; check it with `show`")
    media.delete(keys.review)
    _out(f"Photo {photo_id} approved and published (season {season}).")


def reject_photo(backends: Backends, season: int, place_id: str, photo_id: str, now: datetime) -> None:
    """Reject a photo that is waiting for review and delete its review copy.

    Parameters
    ----------
    backends : Backends
        Table and media bucket.
    season : int
        Season year.
    place_id : str
        The display's place ID.
    photo_id : str
        The photo's ID.
    now : datetime
        The current time; the rejected item expires 30 days later.

    Raises
    ------
    CliError
        If the photo isn't waiting for review.
    """
    photo = _photo_in_review(backends.store, season, place_id, photo_id)
    closed = backends.store.close_photo(
        season,
        photo,
        from_status=PhotoStatus.REVIEW,
        to_status=PhotoStatus.REJECTED,
        caption=None,
        screening=None,
        expires_at=int((now + timedelta(days=REJECTED_PHOTO_KEEP_DAYS)).timestamp()),
    )
    if not closed:
        raise CliError(f"photo {photo_id} changed meanwhile; check it with `show`")
    backends.media.delete(photo_keys(season, place_id, photo_id).review)
    _out(f"Photo {photo_id} rejected (season {season}).")


def set_visibility(store: Store, season: int, target: str, ids: Sequence[str], status: Visibility) -> None:
    """Hide or show one display or note.

    Parameters
    ----------
    store : Store
        Table access.
    season : int
        Season year.
    target : str
        ``display`` or ``note``.
    ids : Sequence of str
        ``<placeId>`` for a display; ``<placeId> <noteId>`` for a note.
    status : Visibility
        The new status.

    Raises
    ------
    CliError
        If the arguments are wrong, the item does not exist, or a display to show has no coordinates.
    """
    sort_key = _target_key(target, ids)
    if target == DISPLAY and status is Visibility.VISIBLE:
        display = store.get_display(season, ids[0])
        if display is not None and display.coords is None:
            raise CliError(
                f"display {ids[0]} has no coordinates (Google retired its place ID), so it can't be shown"
            )
    if not store.set_status(season, sort_key, status):
        raise CliError(f"no {target} found for {' '.join(ids)} in season {season}")
    _out(f"{target} {' '.join(ids)} is now {status} (season {season}).")


def _delete_display(backends: Backends, season: int, place_id: str, assume_yes: bool) -> None:
    """Delete a display with its notes and photos, the photos' files included."""
    entry = backends.store.display_entry(season, place_id)
    if entry is None:
        raise CliError(f"no display {place_id} in season {season}")
    _confirm(
        f"Delete display {place_id} with {len(entry.notes)} notes and {len(entry.photos)} photos "
        f"from season {season}?",
        assume_yes,
    )
    # Files first: if a later step fails, the items are still there to find the files by.
    _remove_photo_files(backends, season, entry.photos)
    backends.store.delete_display(season, place_id)
    _out(
        f"Deleted display {place_id}, {len(entry.notes)} notes and {len(entry.photos)} photos "
        f"(season {season})."
    )


def _delete_photo(backends: Backends, season: int, place_id: str, photo_id: str, assume_yes: bool) -> None:
    """Delete one photo, its files and (if published) its cached copies."""
    photo = _photo(backends.store, season, place_id, photo_id)
    question = f"Delete {photo.status} photo {photo_id} of display {place_id} from season {season}?"
    _confirm(question, assume_yes)
    _remove_photo_files(backends, season, [photo])
    if not backends.store.delete_photo(season, photo):
        raise CliError(f"photo {photo_id} changed meanwhile; its files are gone, run the delete again")
    _out(f"Deleted photo {photo_id} (season {season}).")


def delete_item(backends: Backends, season: int, target: str, ids: Sequence[str], assume_yes: bool) -> None:
    """Delete a display (with its notes and photos), one note or one photo.

    Parameters
    ----------
    backends : Backends
        Table, media bucket and CDN.
    season : int
        Season year.
    target : str
        ``display``, ``note`` or ``photo``.
    ids : Sequence of str
        ``<placeId>`` for a display; ``<placeId> <noteId>`` or ``<placeId> <photoId>`` otherwise.
    assume_yes : bool
        Skip the confirmation question.

    Raises
    ------
    CliError
        If the arguments are wrong, the owner says no, or the item does not exist.
    """
    _check_ids(target, ids)
    if target == DISPLAY:
        _delete_display(backends, season, ids[0], assume_yes)
        return
    if target == PHOTO:
        _delete_photo(backends, season, ids[0], ids[1], assume_yes)
        return
    _confirm(f"Delete note {ids[1]} of display {ids[0]} from season {season}?", assume_yes)
    if not backends.store.delete_note(season, ids[0], ids[1]):
        raise CliError(f"no note {ids[1]} on display {ids[0]} in season {season}")
    _out(f"Deleted note {ids[1]} (season {season}).")


def block_client(store: Store, client_hash: str, reason: str, now: datetime) -> None:
    """Block a client from every write until the salt changes at the next season.

    Parameters
    ----------
    store : Store
        Table access.
    client_hash : str
        Hashed client IP, as ``show`` or ``reports`` prints it.
    reason : str
        Why, for the record.
    now : datetime
        The current time.

    Raises
    ------
    CliError
        If the hash is malformed.
    """
    store.put_block(Block(_client_hash(client_hash), reason, now))
    _out(f"Blocked {client_hash}. Its writes are refused within a few seconds.")


def unblock_client(store: Store, client_hash: str) -> None:
    """Remove a client's block.

    Parameters
    ----------
    store : Store
        Table access.
    client_hash : str
        Hashed client IP.

    Raises
    ------
    CliError
        If the hash is malformed or the client is not blocked.
    """
    if not store.delete_block(_client_hash(client_hash)):
        raise CliError(f"{client_hash} is not blocked")
    _out(f"Unblocked {client_hash}.")


def list_blocks(store: Store) -> None:
    """Print every blocked client.

    Parameters
    ----------
    store : Store
        Table access.
    """
    blocks = store.blocks()
    if not blocks:
        _out("No clients are blocked.")
        return
    for block in blocks:
        _out(f"{block.client_hash}  {iso_utc(block.created_at)}  {block.reason}")


# ---------------------------------------------------------------- command line


def _days(value: str) -> int:
    """Read ``--days``: a whole number of days, at least 1 (argparse reports a ValueError as invalid)."""
    days = int(value)
    if days < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return days


def build_parser() -> argparse.ArgumentParser:
    """Return the command-line parser.

    Returns
    -------
    argparse.ArgumentParser
        Parser for every command.
    """
    parser = argparse.ArgumentParser(prog="scripts/moderate", description=__doc__.splitlines()[0])
    parser.add_argument("--stage", choices=STAGES, required=True)
    parser.add_argument("--profile", default=DEFAULT_PROFILE, help="AWS profile (default: %(default)s)")
    parser.add_argument("--season", type=int, help="season year (default: the current season)")
    commands = parser.add_subparsers(dest="command", required=True)

    reports = commands.add_parser("reports", help="list open reports")
    reports.add_argument("--all", action="store_true", help="include resolved reports")
    commands.add_parser("resolve", help="mark a report as dealt with").add_argument("report_id")
    show = commands.add_parser(
        "show", help="show a display with all its notes and photos, and the commands for each"
    )
    show.add_argument("place_id", help="a place ID, or a map or photo link copied from the site")
    for name in ("hide", "unhide"):
        command = commands.add_parser(name, help=f"{name} a display or a note")
        command.add_argument("target", choices=HIDE_TARGETS)
        command.add_argument(
            "ids",
            nargs="+",
            help="<placeId> for a display; <placeId> <noteId> for a note. The place ID may be a map link.",
        )
    recent = commands.add_parser(
        "recent", help="list the notes and photos added lately, newest first, and the commands for each"
    )
    recent.add_argument(
        "--days", type=_days, default=RECENT_DEFAULT_DAYS, help="how many days back (default: %(default)s)"
    )
    recent.add_argument("--all", action="store_true", help="include photos being processed or rejected")
    find = commands.add_parser(
        "find", help="list the notes and photo captions that contain words, and the commands for each"
    )
    find.add_argument("words", nargs="+", help="each must appear (case is ignored); quote a phrase")
    commands.add_parser("notes", help="list notes held for review, with Claude's category and reasons")
    commands.add_parser("photos", help="list photos waiting for review, with links to look at them")
    approve = commands.add_parser("approve", help="publish a photo that is waiting for review")
    approve.add_argument("place_id")
    approve.add_argument("photo_id")
    approve.add_argument("--caption", help="caption to show (default: the one Claude suggested)")
    reject = commands.add_parser("reject", help="reject a photo that is waiting for review")
    reject.add_argument("place_id")
    reject.add_argument("photo_id")
    delete = commands.add_parser(
        "delete", help="delete a display (with its notes and photos), a note or a photo; can't be undone"
    )
    delete.add_argument("target", choices=DELETE_TARGETS)
    delete.add_argument(
        "ids",
        nargs="+",
        help=(
            "<placeId> for a display; <placeId> <noteId> or <placeId> <photoId> otherwise. The place ID "
            "may be a map link, and a photo may be given as its link alone."
        ),
    )
    delete.add_argument("--yes", action="store_true", help="don't ask for confirmation")
    block = commands.add_parser("block", help="refuse every write from a client hash")
    block.add_argument("client_hash")
    block.add_argument("--reason", required=True)
    commands.add_parser("unblock", help="remove a block").add_argument("client_hash")
    commands.add_parser("blocks", help="list blocked client hashes")
    return parser


def _commands(
    args: argparse.Namespace, listing: Listing, now: datetime
) -> Mapping[str, Callable[[Backends], None]]:
    """Map each command name to what it does with the parsed arguments, in the listing's season."""
    season = listing.season
    return {
        "reports": lambda b: list_reports(b.store, season, args.all),
        "resolve": lambda b: resolve_report(b.store, season, args.report_id),
        "show": lambda b: show_display(b.store, listing, args.place_id),
        "hide": lambda b: set_visibility(b.store, season, args.target, args.ids, Visibility.HIDDEN),
        "unhide": lambda b: set_visibility(b.store, season, args.target, args.ids, Visibility.VISIBLE),
        "recent": lambda b: list_recent(b.store, listing, args.days, args.all, now),
        "find": lambda b: find_posts(b.store, listing, args.words),
        "notes": lambda b: list_held_notes(b.store, listing),
        "photos": lambda b: list_review_photos(b.store, listing),
        "approve": lambda b: approve_photo(b, season, args.place_id, args.photo_id, args.caption),
        "reject": lambda b: reject_photo(b, season, args.place_id, args.photo_id, now),
        "delete": lambda b: delete_item(b, season, args.target, args.ids, args.yes),
        "block": lambda b: block_client(b.store, args.client_hash, args.reason, now),
        "unblock": lambda b: unblock_client(b.store, args.client_hash),
        "blocks": lambda b: list_blocks(b.store),
    }


def run(backends: Backends, argv: Sequence[str], now: datetime | None = None) -> None:
    """Parse arguments and run one command.

    A link copied from the site may stand in for IDs (``_resolve_link``); the season it names is used, and
    contradicting it with ``--season`` is an error.

    Parameters
    ----------
    backends : Backends
        The stage's table, media bucket, CDN and site (or test doubles).
    argv : Sequence of str
        Arguments, ``--stage`` included.
    now : datetime or None, optional
        The time to act at; the clock's if not given (tests fix it).

    Raises
    ------
    CliError
        If the command fails in an expected way, or a link is not one of the stage's site links.
    """
    at = now if now is not None else datetime.now(UTC)
    args, link_season = _resolve_link(build_parser().parse_args(argv), backends.site_url)
    current = _current_season(at)
    season = _season(args.season, link_season, current)
    listing = Listing(args.stage, season, current, backends.site_url, backends.media, _out)
    _commands(args, listing, at)[args.command](backends)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI.

    Parameters
    ----------
    argv : Sequence of str or None, optional
        Arguments; defaults to ``sys.argv[1:]``.

    Returns
    -------
    int
        Exit status: 0 on success, 1 on a reported error.
    """
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    arguments = list(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(arguments)
    try:
        run(_connect(args.stage, args.profile), arguments)
    except CliError as exc:
        logger.error("%s", exc)  # noqa: TRY400 -- an expected error; no traceback wanted
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
