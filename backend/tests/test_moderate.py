"""The owner CLI against moto: reports, show, hide and unhide, delete, blocks, and photo review."""

from __future__ import annotations

import shlex
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import boto3
import pytest

from holiday_lights.media import MediaBucket, photo_keys
from holiday_lights.store import (
    AddPhotosOutcome,
    ApproveOutcome,
    Coordinates,
    Display,
    Note,
    Photo,
    PhotoStatus,
    Report,
    Screening,
    Store,
    Visibility,
    new_item_id,
)
from scripts.moderate import Backends, CliError, build_parser, run
from tests.conftest import MEDIA_BUCKET, PLACE_ID, REGION, object_keys
from tests.images import COMMENT, jpeg, opened, png

NOW = datetime(2026, 12, 10, tzinfo=UTC)
SEASON = "2026"
CLIENT = "0123456789abcdef0123456789abcdef"
SCREENING = Screening("claude", "claude-haiku-5-5", "review", ("a person is prominent",))

Cli = Callable[..., None]


@dataclass
class FakeCdn:
    batches: list[list[str]] = field(default_factory=list)

    def invalidate(self, paths: Sequence[str]) -> str:
        self.batches.append(list(paths))
        return f"I{len(self.batches)}"


@pytest.fixture
def cdn() -> FakeCdn:
    return FakeCdn()


@pytest.fixture
def moderate(store: Store, media: MediaBucket, cdn: FakeCdn) -> Cli:
    backends = Backends(store, media, cdn)

    def call(*args: str) -> None:
        run(backends, ["--stage", "dev", "--season", SEASON, *args])

    return call


def _add(store: Store, note_text: str | None = None) -> Note | None:
    note = Note(new_item_id(NOW), PLACE_ID, note_text, Visibility.VISIBLE, NOW, CLIENT) if note_text else None
    coords = Coordinates(22.07, -159.32, NOW)
    display = Display(PLACE_ID, coords, Visibility.VISIBLE, 1 if note else 0, 0, NOW, CLIENT)
    store.create_display(2026, display, note)
    return note


def _photo(store: Store, status: PhotoStatus, data: bytes | None = None) -> Photo:
    """Add a photo in a status, with the files that status has in the bucket."""
    photo_id = str(uuid.uuid4())
    keys = photo_keys(2026, PLACE_ID, photo_id)
    photo = Photo(photo_id, PLACE_ID, PhotoStatus.PENDING, keys.full, keys.thumb, NOW, CLIENT, expires_at=0)
    assert store.add_pending_photos(2026, PLACE_ID, [photo], 12, NOW) is AddPhotosOutcome.ADDED
    s3 = boto3.client("s3", region_name=REGION)
    if status is PhotoStatus.APPROVED:
        outcome = store.approve_photo(
            2026, photo, from_status=PhotoStatus.PENDING, caption=None, screening=SCREENING, max_photos=12
        )
        assert outcome is ApproveOutcome.APPROVED
        for key in (keys.full, keys.thumb):
            s3.put_object(Bucket=MEDIA_BUCKET, Key=key, Body=jpeg(100, 100))
    elif status is PhotoStatus.REVIEW:
        assert store.close_photo(
            2026,
            photo,
            from_status=PhotoStatus.PENDING,
            to_status=PhotoStatus.REVIEW,
            caption="Suggested caption",
            screening=SCREENING,
            expires_at=None,
        )
        s3.put_object(Bucket=MEDIA_BUCKET, Key=keys.review, Body=jpeg(gps=True) if data is None else data)
    current = store.get_photo(2026, PLACE_ID, photo_id)
    assert current is not None
    return current


def test_hide_and_unhide_display(store: Store, moderate: Cli, capsys):
    _add(store)
    moderate("hide", "display", PLACE_ID)
    assert store.get_display(2026, PLACE_ID).status is Visibility.HIDDEN  # type: ignore[union-attr]
    moderate("unhide", "display", PLACE_ID)
    assert "is now visible" in capsys.readouterr().out
    with pytest.raises(CliError, match="two arguments"):
        moderate("hide", "note", PLACE_ID)
    with pytest.raises(CliError, match="no display"):
        moderate("hide", "display", "ChIJunknownPlace01")


def test_a_retired_display_cannot_be_shown_again(store: Store, moderate: Cli):
    _add(store)
    store.retire_display(2026, PLACE_ID, previous=NOW)
    with pytest.raises(CliError, match="no coordinates"):
        moderate("unhide", "display", PLACE_ID)


def test_reports_and_resolve(store: Store, moderate: Cli, capsys):
    moderate("reports")
    assert "No open reports" in capsys.readouterr().out
    report = Report(new_item_id(NOW), 2026, PLACE_ID, "display", None, "my_home", "Mine", NOW, CLIENT)
    store.put_report(report)
    moderate("reports")
    out = capsys.readouterr().out
    assert report.report_id in out
    assert "my_home" in out
    assert f"reporter={CLIENT}" in out
    moderate("resolve", report.report_id)
    moderate("reports")
    assert "No open reports" in capsys.readouterr().out
    with pytest.raises(CliError, match="no report"):
        moderate("resolve", "missing")


def test_show_lists_notes_and_photos_with_their_authors(store: Store, moderate: Cli, capsys):
    note = _add(store, "Big tree")
    assert note is not None
    photo = _photo(store, PhotoStatus.REVIEW)
    moderate("show", PLACE_ID)
    out = capsys.readouterr().out
    assert f"note {note.note_id}" in out
    assert "Big tree" in out
    assert f"by={CLIENT}" in out
    assert f"photo {photo.photo_id}  review" in out
    with pytest.raises(CliError, match="no display"):
        moderate("show", "ChIJunknownPlace01")


def test_delete_asks_first(store: Store, moderate: Cli, monkeypatch, capsys):
    note = _add(store, "Big tree")
    assert note is not None
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    with pytest.raises(CliError, match="cancelled"):
        moderate("delete", "note", PLACE_ID, note.note_id)
    assert store.display_entry(2026, PLACE_ID).notes  # type: ignore[union-attr]
    monkeypatch.setattr("builtins.input", lambda prompt: "y")
    moderate("delete", "note", PLACE_ID, note.note_id)
    assert store.display_entry(2026, PLACE_ID).notes == ()  # type: ignore[union-attr]
    moderate("delete", "display", PLACE_ID, "--yes")
    assert store.display_entry(2026, PLACE_ID) is None
    assert "Deleted display" in capsys.readouterr().out
    with pytest.raises(CliError, match="no display"):
        moderate("delete", "display", PLACE_ID, "--yes")


def test_block_unblock_and_list(store: Store, moderate: Cli, capsys):
    moderate("block", CLIENT, "--reason", "spam notes")
    assert store.is_blocked(CLIENT)
    moderate("blocks")
    assert "spam notes" in capsys.readouterr().out
    moderate("unblock", CLIENT)
    assert not store.is_blocked(CLIENT)
    with pytest.raises(CliError, match="not blocked"):
        moderate("unblock", CLIENT)
    with pytest.raises(CliError, match="hex"):
        moderate("block", "not-a-hash", "--reason", "x")


def test_parser_requires_stage_and_a_block_reason():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["reports"])
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--stage", "dev", "block", CLIENT])
    args = build_parser().parse_args(["--stage", "dev", "hide", "note", PLACE_ID, "note-id-0001"])
    assert args.ids == [PLACE_ID, "note-id-0001"]
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--stage", "dev", "hide", "photo", PLACE_ID, "photo-id"])


# ---------------------------------------------------------------- photos


def test_photos_lists_the_review_queue_with_view_links(store: Store, moderate: Cli, capsys):
    _add(store)
    moderate("photos")
    assert "No photos waiting for review" in capsys.readouterr().out
    photo = _photo(store, PhotoStatus.REVIEW)
    _photo(store, PhotoStatus.APPROVED)
    moderate("photos")
    out = capsys.readouterr().out
    assert f"{PLACE_ID} {photo.photo_id}" in out
    assert "a person is prominent" in out
    assert "suggested caption: Suggested caption" in out
    review_key = photo_keys(2026, PLACE_ID, photo.photo_id).review
    assert f"https://{MEDIA_BUCKET}.s3.{REGION}.amazonaws.com/{review_key}?" in out
    assert len([line for line in out.splitlines() if line.startswith("    view: ")]) == 1


def test_photos_prints_commands_the_cli_accepts(store: Store, moderate: Cli, capsys):
    _add(store)
    photo = _photo(store, PhotoStatus.REVIEW)
    moderate("photos")
    lines = capsys.readouterr().out.splitlines()
    for command in ("approve", "reject"):
        (line,) = [line for line in lines if line.startswith(f"    {command}:")]
        words = shlex.split(line.split(":", 1)[1])
        assert words[0] == "scripts/moderate"
        args = build_parser().parse_args(words[1:])
        assert (args.stage, args.season, args.command) == ("dev", 2026, command)
        assert (args.place_id, args.photo_id) == (PLACE_ID, photo.photo_id)
    # Pasting the printed line does what it says.
    (approve,) = [line for line in lines if line.startswith("    approve:")]
    moderate("approve", *shlex.split(approve.split(":", 1)[1])[-2:])
    assert store.get_photo(2026, PLACE_ID, photo.photo_id).status is PhotoStatus.APPROVED  # type: ignore[union-attr]


def test_approve_re_encodes_publishes_and_removes_the_review_copy(store: Store, moderate: Cli, capsys):
    _add(store)
    photo = _photo(store, PhotoStatus.REVIEW)
    moderate("approve", PLACE_ID, photo.photo_id, "--caption", "  Lit   palm  ")
    approved = store.get_photo(2026, PLACE_ID, photo.photo_id)
    assert approved is not None
    assert (approved.status, approved.caption) == (PhotoStatus.APPROVED, "Lit palm")
    assert store.get_display(2026, PLACE_ID).photo_count == 1  # type: ignore[union-attr]
    keys = photo_keys(2026, PLACE_ID, photo.photo_id)
    assert object_keys() == sorted([keys.full, keys.thumb])
    published = boto3.client("s3", region_name=REGION).get_object(Bucket=MEDIA_BUCKET, Key=keys.full)
    body = published["Body"].read()
    assert not opened(body).getexif()
    assert COMMENT not in body
    assert "approved and published" in capsys.readouterr().out
    with pytest.raises(CliError, match="not waiting for review"):
        moderate("approve", PLACE_ID, photo.photo_id)


def test_approve_keeps_the_suggested_caption_and_refuses_bad_files(store: Store, moderate: Cli):
    _add(store)
    photo = _photo(store, PhotoStatus.REVIEW)
    moderate("approve", PLACE_ID, photo.photo_id)
    assert store.get_photo(2026, PLACE_ID, photo.photo_id).caption == "Suggested caption"  # type: ignore[union-attr]
    broken = _photo(store, PhotoStatus.REVIEW, png())
    with pytest.raises(CliError, match="at most 120"):
        moderate("approve", PLACE_ID, broken.photo_id, "--caption", "x" * 121)
    with pytest.raises(CliError, match="reject it instead"):
        moderate("approve", PLACE_ID, broken.photo_id)
    with pytest.raises(CliError, match="no photo"):
        moderate("approve", PLACE_ID, str(uuid.uuid4()))


def test_approve_explains_an_expired_review_copy(store: Store, moderate: Cli):
    _add(store)
    photo = _photo(store, PhotoStatus.REVIEW)
    # Review copies expire (S3 lifecycle) but the item waits for the owner.
    boto3.client("s3", region_name=REGION).delete_object(
        Bucket=MEDIA_BUCKET, Key=photo_keys(2026, PLACE_ID, photo.photo_id).review
    )
    with pytest.raises(CliError, match="review copy is gone"):
        moderate("approve", PLACE_ID, photo.photo_id)
    moderate("reject", PLACE_ID, photo.photo_id)
    assert store.get_photo(2026, PLACE_ID, photo.photo_id).status is PhotoStatus.REJECTED  # type: ignore[union-attr]


def test_reject_expires_the_item_and_removes_the_review_copy(store: Store, moderate: Cli):
    _add(store)
    photo = _photo(store, PhotoStatus.REVIEW)
    before = datetime.now(UTC)
    moderate("reject", PLACE_ID, photo.photo_id)
    rejected = store.get_photo(2026, PLACE_ID, photo.photo_id)
    assert rejected is not None
    assert rejected.status is PhotoStatus.REJECTED
    assert rejected.expires_at is not None
    assert rejected.expires_at >= int((before + timedelta(days=30)).timestamp())
    assert object_keys() == []


def test_delete_photo_removes_files_and_invalidates_only_published_paths(
    store: Store, moderate: Cli, cdn: FakeCdn, monkeypatch
):
    _add(store)
    published = _photo(store, PhotoStatus.APPROVED)
    held = _photo(store, PhotoStatus.REVIEW)
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    with pytest.raises(CliError, match="cancelled"):
        moderate("delete", "photo", PLACE_ID, published.photo_id)
    assert cdn.batches == []
    moderate("delete", "photo", PLACE_ID, published.photo_id, "--yes")
    keys = photo_keys(2026, PLACE_ID, published.photo_id)
    assert cdn.batches == [["/" + keys.full, "/" + keys.thumb]]
    assert store.get_photo(2026, PLACE_ID, published.photo_id) is None
    assert store.get_display(2026, PLACE_ID).photo_count == 0  # type: ignore[union-attr]
    moderate("delete", "photo", PLACE_ID, held.photo_id, "--yes")
    assert len(cdn.batches) == 1  # nothing of a held photo was ever on CloudFront
    assert object_keys() == []


def test_delete_display_removes_its_photo_files(store: Store, moderate: Cli, cdn: FakeCdn, capsys):
    _add(store, "Big tree")
    published = _photo(store, PhotoStatus.APPROVED)
    _photo(store, PhotoStatus.REVIEW)
    moderate("delete", "display", PLACE_ID, "--yes")
    assert object_keys() == []
    keys = photo_keys(2026, PLACE_ID, published.photo_id)
    assert cdn.batches == [["/" + keys.full, "/" + keys.thumb]]
    assert store.display_entry(2026, PLACE_ID) is None
    assert "1 notes and 2 photos" in capsys.readouterr().out
