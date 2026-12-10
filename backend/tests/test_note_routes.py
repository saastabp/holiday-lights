"""Note screening in the two note routes, end to end through the router, with a fake note screener (§7.5)."""

from __future__ import annotations

import logging
import shlex
from dataclasses import dataclass, field, replace

import boto3
import pytest

from holiday_lights.config import AnthropicIds, NoteScreeningConfig, NoteScreeningMode
from holiday_lights.context import AppContext
from holiday_lights.note_screening import NoteCategory, NoteScreeningResult
from holiday_lights.router import handle_api_event
from holiday_lights.routes.note_gate import REJECTED_MESSAGE
from holiday_lights.screening_outcomes import Basis, Decision
from holiday_lights.store import NOTE_SCREENING_CAP_PK, AddNoteOutcome, Note, Visibility, new_item_id
from scripts.moderate import build_parser
from tests.conftest import (
    PLACE_ID,
    REGION,
    SCREENING_MODEL,
    TABLE,
    FakeGeocoder,
    body_of,
    kauai_result,
    make_event,
    metric_counts,
)

# Sentinels: neither may appear in any log line, though both go in the owner's email.
NOTE = "SENTINEL-NOTE-0010 call Kimo at home after 9"
REASON = "SENTINEL-REASON-0011"
SEASON = 2026
IDS = AnthropicIds("fdrl_test", "00000000-0000-4000-8000-000000000000", "svac_test")


def _result(decision: Decision, basis: Basis, category: NoteCategory | None) -> NoteScreeningResult:
    return NoteScreeningResult(decision, basis, category, (REASON,), SCREENING_MODEL)


APPROVED = _result(Decision.APPROVE, Basis.MODEL, NoteCategory.FINE)
REJECTED = _result(Decision.REJECT, Basis.MODEL, NoteCategory.SPAM)
HELD = _result(Decision.REVIEW, Basis.MODEL, NoteCategory.PERSONAL)
REFUSED = _result(Decision.REVIEW, Basis.REFUSED, None)
FAILED = _result(Decision.REVIEW, Basis.FAILED, None)


@dataclass
class FakeNoteScreener:
    result: NoteScreeningResult
    texts: list[str] = field(default_factory=list)

    def screen(self, text: str) -> NoteScreeningResult:
        self.texts.append(text)
        return self.result


def screened(
    ctx: AppContext, result: NoteScreeningResult, cap: int = 1000
) -> tuple[AppContext, FakeNoteScreener]:
    """Return the context in claude mode, with a fake screener that answers ``result``."""
    fake = FakeNoteScreener(result)
    settings = NoteScreeningConfig(NoteScreeningMode.CLAUDE, SCREENING_MODEL, cap, IDS)
    return replace(ctx, config=replace(ctx.config, note_screening=settings), note_screener=fake), fake


def call(ctx: AppContext, *args, **kwargs):
    return handle_api_event(ctx, make_event(*args, **kwargs))


def add_display(ctx: AppContext, geocoder: FakeGeocoder, note: str | None = NOTE):
    geocoder.by_place.setdefault(PLACE_ID, [kauai_result()])
    body: dict[str, object] = {"placeId": PLACE_ID}
    if note is not None:
        body["note"] = note
    return call(ctx, "POST /api/displays", body=body)


def add_note(ctx: AppContext, text: str = NOTE):
    return call(ctx, "POST /api/displays/{placeId}/notes", path={"placeId": PLACE_ID}, body={"text": text})


def notes(ctx: AppContext) -> tuple[Note, ...]:
    entry = ctx.store.display_entry(SEASON, PLACE_ID)
    return entry.notes if entry is not None else ()


def cap_count() -> int | None:
    items = boto3.client("dynamodb", region_name=REGION).query(
        TableName=TABLE,
        KeyConditionExpression="PK = :pk",
        ExpressionAttributeValues={":pk": {"S": NOTE_SCREENING_CAP_PK}},
    )["Items"]
    return int(items[0]["count"]["N"]) if items else None


def with_display(ctx: AppContext, geocoder: FakeGeocoder) -> None:
    """Add the display without a note (no screening)."""
    assert add_display(ctx, geocoder, note=None)["statusCode"] == 201


# ---------------------------------------------------------------- published


def test_an_approved_note_is_published_with_its_record(ctx, geocoder, alert_messages, metric_lines):
    with_display(ctx, geocoder)
    sctx, fake = screened(ctx, APPROVED)
    response = add_note(sctx)
    assert response["statusCode"] == 201
    assert body_of(response)["note"]["text"] == NOTE
    (note,) = notes(ctx)
    assert note.status is Visibility.VISIBLE
    assert note.screening is not None
    screening = note.screening
    assert (screening.mode, screening.decision, screening.category) == ("claude", "approve", "fine")
    assert fake.texts == [NOTE]
    assert cap_count() == 1
    assert alert_messages() == []
    assert metric_counts(metric_lines).get("NotesCreated") == 1


def test_a_new_display_with_an_approved_note(ctx, geocoder):
    sctx, _ = screened(ctx, APPROVED)
    response = add_display(sctx, geocoder)
    assert response["statusCode"] == 201
    body = body_of(response)
    assert (body["created"], body["noteHeld"]) == (True, False)
    assert body["display"]["noteCount"] == 1


def test_off_mode_publishes_without_a_call_a_count_or_a_record(ctx, geocoder):
    with_display(ctx, geocoder)
    assert add_note(ctx)["statusCode"] == 201
    (note,) = notes(ctx)
    assert (note.status, note.screening) == (Visibility.VISIBLE, None)
    assert cap_count() is None


# ---------------------------------------------------------------- rejected


def test_a_rejected_note_saves_nothing(ctx, geocoder, alert_messages):
    with_display(ctx, geocoder)
    sctx, _ = screened(ctx, REJECTED)
    response = add_note(sctx)
    assert response["statusCode"] == 422
    assert body_of(response)["error"] == {"code": "note_rejected", "message": REJECTED_MESSAGE}
    assert notes(ctx) == ()
    assert alert_messages() == []


def test_a_rejected_note_creates_no_display_and_costs_no_google_lookup(ctx, geocoder):
    sctx, _ = screened(ctx, REJECTED)
    response = add_display(sctx, geocoder)
    assert response["statusCode"] == 422
    assert body_of(response)["error"]["code"] == "note_rejected"
    assert ctx.store.display_entry(SEASON, PLACE_ID) is None
    assert geocoder.calls == []


def test_a_rejected_note_is_not_added_to_an_existing_display(ctx, geocoder):
    with_display(ctx, geocoder)
    sctx, _ = screened(ctx, REJECTED)
    assert add_display(sctx, geocoder)["statusCode"] == 422
    assert notes(ctx) == ()


def test_rejected_tries_count_against_the_rate_limit(ctx, geocoder, shared):
    with_display(ctx, geocoder)
    sctx, _ = screened(ctx, REJECTED)
    statuses = [add_note(sctx)["statusCode"] for _ in range(21)]
    assert statuses[:20] == [422] * 20
    assert statuses[20] == 429


# ---------------------------------------------------------------- held


def _commands(message: str) -> dict[str, list[str]]:
    """Return the email's commands by label, as the words after scripts/moderate."""
    found = {}
    for line in message.splitlines():
        label, _, rest = line.partition(" with: ")
        if rest.startswith("scripts/moderate "):
            found[label] = shlex.split(rest)[1:]
    return found


def test_a_held_note_is_hidden_and_emailed_to_the_owner(ctx, geocoder, alert_messages, metric_lines):
    with_display(ctx, geocoder)
    sctx, _ = screened(ctx, HELD)
    # A stage the CLI accepts, so the emailed commands parse back.
    sctx = replace(sctx, config=replace(sctx.config, stage="dev"))
    response = add_note(sctx)
    assert response["statusCode"] == 202
    assert body_of(response) == {"held": True}
    (note,) = notes(ctx)
    assert note.status is Visibility.HIDDEN
    assert note.screening is not None
    assert (note.screening.decision, note.screening.category) == ("review", "personal")
    assert note.screening.reasons == (REASON,)
    # The map shows neither the note nor its count.
    listed = body_of(call(ctx, "GET /api/displays"))["displays"]
    assert listed[0]["noteCount"] == 0
    assert "summary" not in listed[0]
    assert body_of(call(ctx, "GET /api/displays/{placeId}", path={"placeId": PLACE_ID}))["notes"] == []
    (message,) = alert_messages()
    assert NOTE in message
    assert REASON in message
    assert "Category: personal" in message
    commands = _commands(message)
    for label, words in (("Publish it", "unhide"), ("Delete it", "delete")):
        args = build_parser().parse_args(commands[label])
        assert (args.stage, args.season, args.command) == ("dev", SEASON, words)
        assert commands[label][4:] == [words, "note", PLACE_ID, note.note_id]
    assert build_parser().parse_args(commands["List held notes"]).command == "notes"
    assert metric_counts(metric_lines).get("NotesCreated") == 1


def test_a_new_display_with_a_held_note_is_added_without_it(ctx, geocoder, alert_messages):
    sctx, _ = screened(ctx, HELD)
    response = add_display(sctx, geocoder)
    assert response["statusCode"] == 201
    body = body_of(response)
    assert (body["created"], body["noteHeld"]) == (True, True)
    assert body["display"]["noteCount"] == 0
    (note,) = notes(ctx)
    assert note.status is Visibility.HIDDEN
    assert len(alert_messages()) == 1


def test_a_held_note_on_an_existing_display(ctx, geocoder):
    with_display(ctx, geocoder)
    sctx, _ = screened(ctx, HELD)
    response = add_display(sctx, geocoder)
    assert response["statusCode"] == 200
    body = body_of(response)
    assert (body["created"], body["noteAdded"], body["noteHeld"]) == (False, True, True)
    assert body["display"]["noteCount"] == 0


def test_a_refusal_is_held_with_a_notice_and_no_error_count(ctx, geocoder, alert_messages, metric_lines):
    with_display(ctx, geocoder)
    sctx, _ = screened(ctx, REFUSED)
    assert add_note(sctx)["statusCode"] == 202
    (message,) = alert_messages()
    assert "Category: none (Claude declined to screen it)" in message
    assert "ScreeningErrors" not in metric_counts(metric_lines)


def test_a_failed_screening_is_held_and_counted_without_a_notice(ctx, geocoder, alert_messages, metric_lines):
    with_display(ctx, geocoder)
    sctx, _ = screened(ctx, FAILED)
    assert add_note(sctx)["statusCode"] == 202
    (note,) = notes(ctx)
    assert note.status is Visibility.HIDDEN
    assert alert_messages() == []
    assert metric_counts(metric_lines)["ScreeningErrors"] == 1


def test_past_the_daily_cap_notes_are_held_without_a_call(ctx, geocoder, alert_messages):
    with_display(ctx, geocoder)
    sctx, fake = screened(ctx, APPROVED, cap=1)
    assert add_note(sctx, "first")["statusCode"] == 201
    assert add_note(sctx, "second")["statusCode"] == 202
    assert add_note(sctx, "third")["statusCode"] == 202
    assert fake.texts == ["first"]
    assert cap_count() == 3
    held = [note for note in notes(ctx) if note.status is Visibility.HIDDEN]
    assert [note.screening.reasons for note in held if note.screening] == [
        ("daily note screening cap reached",)
    ] * 2
    # One notice, the first time the cap is passed.
    (message,) = alert_messages()
    assert "notes were screened today, the daily cap" in message
    assert "scripts/moderate --stage test --season 2026 notes" in message


def test_a_held_note_on_a_full_display_sends_no_notice(ctx, geocoder, alert_messages, clock, shared):
    with_display(ctx, geocoder)
    limit = shared.limits.notes_per_display
    for index in range(limit):
        note = Note(new_item_id(clock()), PLACE_ID, f"note {index}", Visibility.VISIBLE, clock(), "hash")
        assert ctx.store.add_note(SEASON, note, limit) is AddNoteOutcome.ADDED
    sctx, _ = screened(ctx, HELD)
    response = add_note(sctx)
    assert response["statusCode"] == 409
    assert alert_messages() == []


# ---------------------------------------------------------------- logs


@pytest.mark.parametrize("result", [APPROVED, REJECTED, HELD, REFUSED, FAILED])
def test_logs_never_hold_the_note_or_claudes_reasons(ctx, geocoder, caplog, result):
    # The app's own loggers at DEBUG (botocore's DEBUG output holds request bodies; Lambda runs at INFO).
    caplog.set_level(logging.INFO)
    caplog.set_level(logging.DEBUG, logger="holiday_lights")
    sctx, _ = screened(ctx, result)
    add_display(sctx, geocoder)
    add_note(sctx)
    assert NOTE not in caplog.text
    assert REASON not in caplog.text
    lines = [record.getMessage() for record in caplog.records]
    outcomes = [line for line in lines if line.startswith("note_screening.result ")]
    assert outcomes
    assert all(f"length={len(NOTE)}" in line and f"decision={result.decision}" in line for line in outcomes)
    if result.decision is Decision.REJECT:
        assert all("note_id=- " in line for line in outcomes)
