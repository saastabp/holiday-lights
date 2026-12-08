"""DynamoDB store behaviour against moto: conditional creates, note limits, grouping, status, counters."""

from __future__ import annotations

from datetime import UTC, datetime

from holiday_lights.store import (
    AddNoteOutcome,
    Display,
    Note,
    Report,
    Store,
    Visibility,
    display_sk,
    new_item_id,
    note_sk,
)
from tests.conftest import OTHER_PLACE_ID, PLACE_ID

SEASON = 2026
NOW = datetime(2026, 12, 10, 4, 0, tzinfo=UTC)


def _display(place_id: str = PLACE_ID, note_count: int = 0) -> Display:
    return Display(place_id, 22.07, -159.32, NOW, Visibility.VISIBLE, note_count, 0, NOW, "client")


def _note(place_id: str = PLACE_ID, text: str = "Lovely") -> Note:
    return Note(new_item_id(NOW), place_id, text, Visibility.VISIBLE, NOW, "client")


def test_create_display_is_conditional(store: Store):
    note = _note()
    assert store.create_display(SEASON, _display(note_count=1), note) is True
    assert store.create_display(SEASON, _display(), _note(text="Second")) is False
    entry = store.display_entry(SEASON, PLACE_ID)
    assert entry is not None
    assert [n.text for n in entry.notes] == ["Lovely"]
    assert entry.display.note_count == 1


def test_add_note_outcomes(store: Store):
    assert store.add_note(SEASON, _note(), max_notes=2) is AddNoteOutcome.NOT_FOUND
    store.create_display(SEASON, _display(), None)
    assert store.add_note(SEASON, _note(), max_notes=2) is AddNoteOutcome.ADDED
    assert store.add_note(SEASON, _note(), max_notes=2) is AddNoteOutcome.ADDED
    assert store.add_note(SEASON, _note(), max_notes=2) is AddNoteOutcome.LIMIT_REACHED
    store.set_status(SEASON, display_sk(PLACE_ID), Visibility.HIDDEN)
    assert store.add_note(SEASON, _note(), max_notes=5) is AddNoteOutcome.HIDDEN


def test_display_entry_ignores_place_ids_sharing_a_prefix(store: Store):
    store.create_display(SEASON, _display(PLACE_ID, 1), _note(PLACE_ID, "mine"))
    longer = PLACE_ID + "X"
    store.create_display(SEASON, _display(longer, 1), _note(longer, "other"))
    entry = store.display_entry(SEASON, PLACE_ID)
    assert entry is not None
    assert [n.text for n in entry.notes] == ["mine"]
    assert {e.display.place_id for e in store.season_entries(SEASON)} == {PLACE_ID, longer}


def test_hidden_note_is_not_visible(store: Store):
    note = _note()
    store.create_display(SEASON, _display(note_count=1), note)
    assert store.set_status(SEASON, note_sk(PLACE_ID, note.note_id), Visibility.HIDDEN) is True
    entry = store.display_entry(SEASON, PLACE_ID)
    assert entry is not None
    assert entry.visible_notes() == ()
    assert store.set_status(SEASON, display_sk(OTHER_PLACE_ID), Visibility.HIDDEN) is False


def test_reports_round_trip(store: Store):
    report = Report(new_item_id(NOW), SEASON, PLACE_ID, "display", None, "my_home", "Please remove", NOW, "c")
    store.put_report(report)
    assert store.reports(SEASON) == [report]


def test_counter_increments(store: Store):
    assert store.increment_counter("RATE#c", "notes#0", 100) == 1
    assert store.increment_counter("RATE#c", "notes#0", 100) == 2
