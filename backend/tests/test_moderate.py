"""The owner CLI against moto: reports, show, recent and find, hide and unhide, delete, blocks, photo
review and site links."""

from __future__ import annotations

import re
import shlex
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

import boto3
import pytest

from holiday_lights.media import MediaBucket, photo_keys
from holiday_lights.store import (
    AddNoteOutcome,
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
SITE = "https://dtest.cloudfront.net"
MAP_LINK = f"{SITE}/?d={PLACE_ID}"
OTHER_PLACE = "ChIJtestPlaceId0002"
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
def backends(store: Store, media: MediaBucket, cdn: FakeCdn) -> Backends:
    return Backends(store, media, cdn, SITE)


@pytest.fixture
def moderate(backends: Backends) -> Cli:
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
    elif status is PhotoStatus.REJECTED:
        assert store.close_photo(
            2026,
            photo,
            from_status=PhotoStatus.PENDING,
            to_status=PhotoStatus.REJECTED,
            caption=None,
            screening=SCREENING,
            expires_at=int((NOW + timedelta(days=1)).timestamp()),
        )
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


# ---------------------------------------------------------------- site links and printed commands


def _photo_link(photo: Photo, thumb: bool = False) -> str:
    keys = photo_keys(2026, photo.place_id, photo.photo_id)
    return f"{SITE}/{keys.thumb if thumb else keys.full}"


def _printed_commands(out: str) -> list[tuple[str, list[str]]]:
    """Return each printed command line as (label, words after scripts/moderate)."""
    commands = []
    for line in out.splitlines():
        label, _, rest = line.strip().partition(":")
        if rest.strip().startswith("scripts/moderate "):
            commands.append((label, shlex.split(rest)[1:]))
    return commands


def test_show_takes_a_map_or_photo_link(store: Store, moderate: Cli, capsys):
    _add(store, "Big tree")
    photo = _photo(store, PhotoStatus.APPROVED)
    for link in (MAP_LINK, f"{MAP_LINK}&year=2026", _photo_link(photo), _photo_link(photo, thumb=True)):
        moderate("show", link)
        assert f"Display {PLACE_ID} (season 2026)" in capsys.readouterr().out


def test_show_prints_links_and_commands_the_cli_accepts(store: Store, moderate: Cli, capsys):
    note = _add(store, "Big tree")
    assert note is not None
    published = _photo(store, PhotoStatus.APPROVED)
    held = _photo(store, PhotoStatus.REVIEW)
    moderate("show", PLACE_ID)
    out = capsys.readouterr().out
    (map_line,) = [line for line in out.splitlines() if line.strip().startswith("map:")]
    assert map_line.split(":", 1)[1].strip().startswith(MAP_LINK)
    assert f"view:    {_photo_link(published)}" in out
    review_key = photo_keys(2026, PLACE_ID, held.photo_id).review
    assert f"https://{MEDIA_BUCKET}.s3.{REGION}.amazonaws.com/{review_key}?" in out

    found: dict[tuple[str, ...], str] = {}
    for label, words in _printed_commands(out):
        args = build_parser().parse_args(words)
        assert (args.stage, args.season, args.command) == ("dev", 2026, label)
        found[tuple(words[4:])] = label
    assert ("hide", "display", PLACE_ID) in found
    assert ("delete", "display", PLACE_ID) in found
    assert ("hide", "note", PLACE_ID, note.note_id) in found
    assert ("delete", "note", PLACE_ID, note.note_id) in found
    assert ("delete", "photo", PLACE_ID, published.photo_id) in found
    assert ("approve", PLACE_ID, held.photo_id) in found
    assert ("reject", PLACE_ID, held.photo_id) in found
    assert ("approve", PLACE_ID, published.photo_id) not in found  # only a photo in review
    assert ("block", CLIENT, "--reason", f"note {note.note_id} on {PLACE_ID}") in found

    # Pasting a printed line does what it says, and `show` then offers the opposite.
    (hide_note,) = [words[4:] for _, words in _printed_commands(out) if words[4:6] == ["hide", "note"]]
    moderate(*hide_note)
    assert store.display_entry(2026, PLACE_ID).visible_notes() == ()  # type: ignore[union-attr]
    moderate("show", PLACE_ID)
    unhide = [words[4:] for _, words in _printed_commands(capsys.readouterr().out) if words[4] == "unhide"]
    assert unhide == [["unhide", "note", PLACE_ID, note.note_id]]


def test_a_retired_display_is_shown_without_a_map_link_or_unhide(store: Store, moderate: Cli, capsys):
    _add(store)
    store.retire_display(2026, PLACE_ID, previous=NOW)
    moderate("show", PLACE_ID)
    out = capsys.readouterr().out
    assert "map:" not in out
    assert [words[4] for _, words in _printed_commands(out)] == ["delete", "block"]


def test_links_stand_in_for_ids(store: Store, moderate: Cli, cdn: FakeCdn):
    note = _add(store, "Big tree")
    assert note is not None
    moderate("hide", "note", MAP_LINK, note.note_id)
    assert store.display_entry(2026, PLACE_ID).visible_notes() == ()  # type: ignore[union-attr]
    moderate("hide", "display", f"https://www.{SITE.removeprefix('https://')}/?d={PLACE_ID}")
    assert store.get_display(2026, PLACE_ID).status is Visibility.HIDDEN  # type: ignore[union-attr]
    moderate("unhide", "display", MAP_LINK)
    by_full, by_thumb = _photo(store, PhotoStatus.APPROVED), _photo(store, PhotoStatus.APPROVED)
    moderate("delete", "photo", _photo_link(by_full), "--yes")
    moderate("delete", "photo", _photo_link(by_thumb, thumb=True), "--yes")
    for photo in (by_full, by_thumb):
        assert store.get_photo(2026, PLACE_ID, photo.photo_id) is None
    assert len(cdn.batches) == 2
    assert object_keys() == []


def test_a_link_sets_the_season_and_must_agree_with_season(store: Store, backends: Backends, capsys):
    _add(store)
    photo = _photo(store, PhotoStatus.APPROVED)
    # No --season: the link's season is used, whatever today's season is.
    run(backends, ["--stage", "dev", "show", _photo_link(photo)])
    run(backends, ["--stage", "dev", "show", f"{MAP_LINK}&year=2026"])
    assert capsys.readouterr().out.count(f"Display {PLACE_ID} (season 2026)") == 2
    with pytest.raises(CliError, match="season 2026, but --season says 2027"):
        run(backends, ["--stage", "dev", "--season", "2027", "show", _photo_link(photo)])


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (("show", f"https://kauaiholidaylights.com/?d={PLACE_ID}"), "is not a link to"),
        (("show", MAP_LINK.replace("https://", "http://")), "is not a link to"),
        (("show", f"{SITE}/about?d={PLACE_ID}"), "neither a link to a display"),
        (("show", f"{SITE}/?year=2026"), "neither a link to a display"),
        (("show", "https://[broken"), "is not a link"),
        (("delete", "photo", MAP_LINK), "photo link on its own"),
    ],
)
def test_links_that_are_refused(store: Store, moderate: Cli, args: tuple[str, ...], message: str):
    _add(store)
    with pytest.raises(CliError, match=re.escape(message)):
        moderate(*args)


def test_a_photo_link_never_stands_for_a_display_or_note(store: Store, moderate: Cli):
    note = _add(store, "Big tree")
    assert note is not None
    link = _photo_link(_photo(store, PhotoStatus.APPROVED))
    with pytest.raises(CliError, match="a display needs a map link"):
        moderate("delete", "display", link, "--yes")
    with pytest.raises(CliError, match="a note needs a map link"):
        moderate("hide", "note", link, note.note_id)
    with pytest.raises(CliError, match="photo link on its own"):
        moderate("delete", "photo", link, "extra", "--yes")
    assert store.display_entry(2026, PLACE_ID) is not None


# ---------------------------------------------------------------- recent and find


def _other_display(store: Store) -> None:
    coords = Coordinates(21.97, -159.37, NOW)
    display = Display(OTHER_PLACE, coords, Visibility.VISIBLE, 0, 0, NOW, CLIENT)
    assert store.create_display(2026, display, None)


def _note_at(store: Store, place_id: str, text: str, when: datetime) -> Note:
    note = Note(new_item_id(when), place_id, text, Visibility.VISIBLE, when, CLIENT)
    assert store.add_note(2026, note, 100) is AddNoteOutcome.ADDED
    return note


def _listed(backends: Backends, capsys: pytest.CaptureFixture[str], *args: str) -> str:
    """Run a command an hour after NOW and return what it printed."""
    run(backends, ["--stage", "dev", "--season", SEASON, *args], now=NOW + timedelta(hours=1))
    return capsys.readouterr().out


def _headings(out: str) -> list[str]:
    """Return the "<kind> <placeId> <id>" headings that recent and find printed, in order."""
    return [line.split("  ")[0] for line in out.splitlines() if line.startswith(("note ", "photo "))]


def test_recent_lists_the_last_days_across_displays_newest_first(store: Store, backends: Backends, capsys):
    _add(store)
    _other_display(store)
    old = _note_at(store, PLACE_ID, "Lit since Thanksgiving", NOW - timedelta(days=10))
    newer = _note_at(store, OTHER_PLACE, "Big tree", NOW - timedelta(days=1))
    published = _photo(store, PhotoStatus.APPROVED)
    pending = _photo(store, PhotoStatus.PENDING)
    rejected = _photo(store, PhotoStatus.REJECTED)

    out = _listed(backends, capsys, "recent")
    assert "Season 2026: 1 notes and 1 photos added in the last 7 days, newest first." in out
    assert _headings(out) == [f"photo {PLACE_ID} {published.photo_id}", f"note {OTHER_PLACE} {newer.note_id}"]

    headings = _headings(_listed(backends, capsys, "recent", "--days", "30", "--all"))
    assert set(headings[:3]) == {f"photo {PLACE_ID} {p.photo_id}" for p in (published, pending, rejected)}
    assert headings[3:] == [f"note {OTHER_PLACE} {newer.note_id}", f"note {PLACE_ID} {old.note_id}"]


def test_recent_prints_links_and_commands_the_cli_accepts(store: Store, backends: Backends, capsys):
    note = _add(store, "Big tree")
    assert note is not None
    published = _photo(store, PhotoStatus.APPROVED)
    out = _listed(backends, capsys, "recent")
    (map_line,) = [line for line in out.splitlines() if line.strip().startswith("map:")]
    assert map_line.split(":", 1)[1].strip().startswith(MAP_LINK)
    assert f"view:    {_photo_link(published)}" in out
    found = set()
    for label, words in _printed_commands(out):
        args = build_parser().parse_args(words)
        assert (args.stage, args.season, args.command) == ("dev", 2026, label)
        found.add(tuple(words[4:]))
    assert ("hide", "note", PLACE_ID, note.note_id) in found
    assert ("delete", "photo", PLACE_ID, published.photo_id) in found

    # A note on a display that isn't on the map gets no map link.
    _listed(backends, capsys, "hide", "display", PLACE_ID)
    assert "map:" not in _listed(backends, capsys, "recent")


@pytest.mark.parametrize("days", ["0", "-1", "two", "1.5"])
def test_recent_days_is_a_whole_number_of_at_least_one(days: str):
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--stage", "dev", "recent", "--days", days])
    assert build_parser().parse_args(["--stage", "dev", "recent"]).days == 7


def test_find_needs_every_word_ignores_case_and_includes_every_status(
    store: Store, backends: Backends, capsys
):
    tree = _add(store, "Big TREE with reindeer")
    assert tree is not None
    _other_display(store)
    roof = _note_at(store, OTHER_PLACE, "Reindeer on the roof", NOW - timedelta(days=40))
    _listed(backends, capsys, "hide", "note", OTHER_PLACE, roof.note_id)
    in_review = _photo(store, PhotoStatus.REVIEW)  # captioned "Suggested caption"
    _photo(store, PhotoStatus.APPROVED)  # no caption

    def find(*words: str) -> list[str]:
        return _headings(_listed(backends, capsys, "find", *words))

    out = _listed(backends, capsys, "find", "reindeer")
    assert "Season 2026: 2 notes and 0 photos contain reindeer, newest first." in out
    assert _headings(out) == [f"note {PLACE_ID} {tree.note_id}", f"note {OTHER_PLACE} {roof.note_id}"]
    assert find("tree", "REINDEER") == [f"note {PLACE_ID} {tree.note_id}"]
    assert find("big reindeer") == []
    assert find("suggested") == [f"photo {PLACE_ID} {in_review.photo_id}"]
    with pytest.raises(CliError, match="at least one word"):
        find(" ")


@pytest.mark.parametrize(
    "words",
    [("lihue",), ("LĪHUʻE",), ("kapaa",), ("Kapaʻa",), ("kapa‘a", "lihu'e"), ("Café",), ("cafe",)],
)
def test_find_ignores_the_okina_kahako_and_accents(
    store: Store, backends: Backends, capsys, words: tuple[str, ...]
):
    note = _add(store, "Best lights between Līhuʻe and Kapa'a, near the CAFÉ")
    assert note is not None
    assert _headings(_listed(backends, capsys, "find", *words)) == [f"note {PLACE_ID} {note.note_id}"]


@pytest.mark.parametrize("words", [("ʻ",), ("'", " ")])
def test_find_needs_more_than_an_okina(store: Store, backends: Backends, capsys, words: tuple[str, ...]):
    _add(store, "Big tree")
    with pytest.raises(CliError, match="at least one word"):
        _listed(backends, capsys, "find", *words)


HELD_SCREENING = Screening(
    "claude", "claude-haiku-5-5", "review", ("names a private person",), category="personal"
)


def _held_note(store: Store, place_id: str, text: str, when: datetime, screening: Screening | None) -> Note:
    note = Note(new_item_id(when), place_id, text, Visibility.HIDDEN, when, CLIENT, screening=screening)
    assert store.add_note(2026, note, 100) is AddNoteOutcome.ADDED
    return note


def test_notes_lists_held_notes_oldest_first_with_claudes_verdict(store: Store, backends: Backends, capsys):
    _add(store, "Big tree")
    _other_display(store)
    newer = _held_note(store, OTHER_PLACE, "Call Kimo after 9", NOW - timedelta(hours=1), HELD_SCREENING)
    older = _held_note(store, PLACE_ID, "Ask for Leilani", NOW - timedelta(days=2), HELD_SCREENING)
    # Not held: hidden by the owner (no record, or one Claude approved), or published from review.
    _held_note(store, PLACE_ID, "Hidden by hand", NOW, None)
    _held_note(store, PLACE_ID, "Approved, then hidden", NOW, replace(HELD_SCREENING, decision="approve"))
    published = Note(new_item_id(NOW), PLACE_ID, "Published", Visibility.VISIBLE, NOW, CLIENT, HELD_SCREENING)
    assert store.add_note(2026, published, 100) is AddNoteOutcome.ADDED

    out = _listed(backends, capsys, "notes")
    assert _headings(out) == [f"note {PLACE_ID} {older.note_id}", f"note {OTHER_PLACE} {newer.note_id}"]
    assert "screening: claude (claude-haiku-5-5) said review (personal): names a private person" in out
    assert "Ask for Leilani" in out
    assert MAP_LINK in out
    found = {}
    for label, words in _printed_commands(out):
        args = build_parser().parse_args(words)
        assert (args.stage, args.season, args.command) == ("dev", 2026, label)
        found[tuple(words[4:])] = label
    assert ("unhide", "note", PLACE_ID, older.note_id) in found
    assert ("delete", "note", OTHER_PLACE, newer.note_id) in found


def test_notes_says_when_none_are_held(store: Store, backends: Backends, capsys):
    _add(store, "Big tree")
    assert "No notes held for review in season 2026." in _listed(backends, capsys, "notes")
