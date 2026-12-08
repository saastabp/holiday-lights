"""Owner moderation CLI: reports, displays, notes, photos and the block list (PLAN §7.4).

Run it through ``scripts/moderate`` from the repository root, for example::

    scripts/moderate --stage prod reports
    scripts/moderate --stage prod show <placeId>
    scripts/moderate --stage prod hide note <placeId> <noteId>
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
from holiday_lights.season import season_for
from holiday_lights.store import (
    REJECTED_PHOTO_KEEP_DAYS,
    ApproveOutcome,
    Block,
    Photo,
    PhotoStatus,
    Store,
    Visibility,
    display_sk,
    iso_utc,
    note_sk,
)
from holiday_lights.validation import normalize_text

if TYPE_CHECKING:
    from mypy_boto3_cloudfront import CloudFrontClient

logger = logging.getLogger("moderate")

REPO_ROOT = Path(__file__).resolve().parents[2]
PARAMS_DIR = REPO_ROOT / "infra" / "params"
DEFAULT_PROFILE = "living"
TABLE_OUTPUT = "TableName"
MEDIA_BUCKET_OUTPUT = "MediaBucketName"
DISTRIBUTION_OUTPUT = "DistributionId"
STAGES = ("dev", "prod")
DISPLAY = "display"
NOTE = "note"
PHOTO = "photo"
HIDE_TARGETS = (DISPLAY, NOTE)
DELETE_TARGETS = (DISPLAY, NOTE, PHOTO)
CLIENT_HASH_PATTERN = re.compile(rf"[0-9a-f]{{{CLIENT_HASH_HEX_CHARS}}}")
CONFIRM_ANSWERS = ("y", "yes")
# How long the link to a photo waiting for review works.
REVIEW_LINK_SECONDS = 3600
# How the owner runs this CLI from the repository root; used in the commands it prints.
SCRIPT = "scripts/moderate"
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
    """What the commands work on: the stage's table, media bucket and CDN (moto and a fake in tests).

    Parameters
    ----------
    store : Store
        Table access.
    media : MediaBucket
        The media bucket.
    cdn : PathInvalidator
        Removes deleted photos from CloudFront's cache.
    """

    store: Store
    media: MediaBucket
    cdn: PathInvalidator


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
    """Find the stage's table, media bucket and distribution from its stack outputs."""
    params = _stage_params(stage)
    region = params.get("awsRegion")
    stack = params.get("stackName")
    if not isinstance(region, str) or not isinstance(stack, str):
        raise CliError(f"infra/params/{stage}.json needs awsRegion and stackName")
    session = boto3.session.Session(profile_name=profile, region_name=region)
    stacks = session.client("cloudformation").describe_stacks(StackName=stack)["Stacks"]
    outputs = {o.get("OutputKey"): o.get("OutputValue") for o in stacks[0].get("Outputs", [])}
    names = {key: outputs.get(key) for key in (TABLE_OUTPUT, MEDIA_BUCKET_OUTPUT, DISTRIBUTION_OUTPUT)}
    missing = [key for key, value in names.items() if not value]
    if missing:
        raise CliError(f"stack {stack} has no {', '.join(missing)} output; deploy it first")
    return Backends(
        store=Store(session.client("dynamodb"), str(names[TABLE_OUTPUT])),
        media=MediaBucket(session.client("s3", config=S3_CLIENT_CONFIG), str(names[MEDIA_BUCKET_OUTPUT])),
        cdn=CloudFrontInvalidator(session.client("cloudfront"), str(names[DISTRIBUTION_OUTPUT])),
    )


def _current_season() -> int:
    """Return the current season from the shared settings."""
    season = load_shared_settings().season
    return season_for(datetime.now(UTC), season.timezone, season.start_month)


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


def show_display(store: Store, season: int, place_id: str) -> None:
    """Print a display with all its notes and photos, hidden and unapproved ones included, and their authors.

    Parameters
    ----------
    store : Store
        Table access.
    season : int
        Season year.
    place_id : str
        The display's place ID.

    Raises
    ------
    CliError
        If there is no such display.
    """
    entry = store.display_entry(season, place_id)
    if entry is None:
        raise CliError(f"no display {place_id} in season {season}")
    display = entry.display
    coords = (
        f"{display.coords.lat},{display.coords.lng} (fetched {iso_utc(display.coords.geocoded_at)})"
        if display.coords is not None
        else "none (Google retired the place ID)"
    )
    _out(f"Display {place_id} (season {season})")
    _out(f"    status={display.status}  notes={display.note_count}  photos={display.photo_count}")
    _out(f"    coordinates={coords}")
    _out(f"    added={iso_utc(display.created_at)}  by={display.client_hash}")
    for note in entry.notes:
        _out(f"  note {note.note_id}  {note.status:<7} {iso_utc(note.created_at)}  by={note.client_hash}")
        _out(f"    {note.text}")
    for photo in entry.photos:
        added = iso_utc(photo.created_at)
        _out(f"  photo {photo.photo_id}  {photo.status:<8} {added}  by={photo.client_hash}")
        if photo.caption:
            _out(f"    {photo.caption}")


def _command(stage: str, season: int, *words: str) -> str:
    """Return a ready-to-paste command line for this CLI."""
    return shlex.join([SCRIPT, "--stage", stage, "--season", str(season), *words])


def list_review_photos(backends: Backends, stage: str, season: int) -> None:
    """Print the photos waiting for review, each with a temporary link and the commands to decide it.

    Parameters
    ----------
    backends : Backends
        Table and media bucket.
    stage : str
        The stage, for the printed commands.
    season : int
        Season year.
    """
    photos = backends.store.photos_with_status(season, PhotoStatus.REVIEW)
    if not photos:
        _out(f"No photos waiting for review in season {season}.")
        return
    _out('Add --caption "…" to approve with your own caption; otherwise the suggested one, if any, is used.')
    for photo in photos:
        keys = photo_keys(season, photo.place_id, photo.photo_id)
        screening = photo.screening
        _out(f"{photo.place_id} {photo.photo_id}  {iso_utc(photo.created_at)}  by={photo.client_hash}")
        if screening is not None:
            model = f" ({screening.model})" if screening.model else ""
            reasons = "; ".join(screening.reasons)
            _out(f"    screening: {screening.mode}{model} said {screening.decision}: {reasons}")
        if photo.caption:
            _out(f"    suggested caption: {photo.caption}")
        _out(f"    view: {backends.media.presigned_get(keys.review, REVIEW_LINK_SECONDS)}")
        _out(f"    approve: {_command(stage, season, 'approve', photo.place_id, photo.photo_id)}")
        _out(f"    reject:  {_command(stage, season, 'reject', photo.place_id, photo.photo_id)}")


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
    commands.add_parser("show", help="show a display with all its notes and photos").add_argument("place_id")
    for name in ("hide", "unhide"):
        command = commands.add_parser(name, help=f"{name} a display or a note")
        command.add_argument("target", choices=HIDE_TARGETS)
        command.add_argument("ids", nargs="+", help="<placeId> for a display; <placeId> <noteId> for a note")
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
        "ids", nargs="+", help="<placeId> for a display; <placeId> <noteId> or <placeId> <photoId> otherwise"
    )
    delete.add_argument("--yes", action="store_true", help="don't ask for confirmation")
    block = commands.add_parser("block", help="refuse every write from a client hash")
    block.add_argument("client_hash")
    block.add_argument("--reason", required=True)
    commands.add_parser("unblock", help="remove a block").add_argument("client_hash")
    commands.add_parser("blocks", help="list blocked client hashes")
    return parser


def _commands(args: argparse.Namespace, season: int) -> Mapping[str, Callable[[Backends], None]]:
    """Map each command name to what it does with the parsed arguments."""
    return {
        "reports": lambda b: list_reports(b.store, season, args.all),
        "resolve": lambda b: resolve_report(b.store, season, args.report_id),
        "show": lambda b: show_display(b.store, season, args.place_id),
        "hide": lambda b: set_visibility(b.store, season, args.target, args.ids, Visibility.HIDDEN),
        "unhide": lambda b: set_visibility(b.store, season, args.target, args.ids, Visibility.VISIBLE),
        "photos": lambda b: list_review_photos(b, args.stage, season),
        "approve": lambda b: approve_photo(b, season, args.place_id, args.photo_id, args.caption),
        "reject": lambda b: reject_photo(b, season, args.place_id, args.photo_id, datetime.now(UTC)),
        "delete": lambda b: delete_item(b, season, args.target, args.ids, args.yes),
        "block": lambda b: block_client(b.store, args.client_hash, args.reason, datetime.now(UTC)),
        "unblock": lambda b: unblock_client(b.store, args.client_hash),
        "blocks": lambda b: list_blocks(b.store),
    }


def run(backends: Backends, argv: Sequence[str]) -> None:
    """Parse arguments and run one command.

    Parameters
    ----------
    backends : Backends
        The stage's table, media bucket and CDN (or test doubles).
    argv : Sequence of str
        Arguments, ``--stage`` included.

    Raises
    ------
    CliError
        If the command fails in an expected way.
    """
    args = build_parser().parse_args(argv)
    season = args.season or _current_season()
    _commands(args, season)[args.command](backends)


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
