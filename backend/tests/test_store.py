"""DynamoDB store behaviour against moto: conditional creates, note limits, grouping, status, counters,
the refresh job's reads and writes, deletes, and the block list."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from holiday_lights.store import (
    AddNoteOutcome,
    Block,
    Coordinates,
    Display,
    Note,
    Report,
    Screening,
    Store,
    StoreDataError,
    Visibility,
    display_sk,
    new_item_id,
    note_sk,
    season_pk,
)
from tests.conftest import OTHER_PLACE_ID, PLACE_ID, TABLE

SEASON = 2026
NOW = datetime(2026, 12, 10, 4, 0, tzinfo=UTC)
COORDS = Coordinates(22.07, -159.32, NOW)


def _display(
    place_id: str = PLACE_ID, note_count: int = 0, coords: Coordinates | None = COORDS
) -> Display:
    return Display(place_id, coords, Visibility.VISIBLE, note_count, 0, NOW, "client")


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


def test_a_held_notes_screening_record_round_trips(store: Store):
    screening = Screening("claude", "claude-haiku-5-5", "review", ("names a person",), category="personal")
    held = Note(new_item_id(NOW), PLACE_ID, "Ask for Kimo", Visibility.HIDDEN, NOW, "client", screening)
    unscreened = _note(text="From before M5")
    store.create_display(SEASON, _display(note_count=1), held)
    assert store.add_note(SEASON, unscreened, max_notes=5) is AddNoteOutcome.ADDED
    entry = store.display_entry(SEASON, PLACE_ID)
    assert entry is not None
    assert set(entry.notes) == {held, unscreened}
    assert entry.visible_notes() == (unscreened,)


def test_reports_round_trip(store: Store):
    report = Report(new_item_id(NOW), SEASON, PLACE_ID, "display", None, "my_home", "Please remove", NOW, "c")
    store.put_report(report)
    assert store.reports(SEASON) == [report]


def test_counter_increments(store: Store):
    assert store.increment_counter("RATE#c", "notes#0", 100) == 1
    assert store.increment_counter("RATE#c", "notes#0", 100) == 2


def test_resolve_report(store: Store):
    report = Report(new_item_id(NOW), SEASON, PLACE_ID, "display", None, "other", None, NOW, "c")
    store.put_report(report)
    assert store.resolve_report(SEASON, report.report_id) is True
    assert store.reports(SEASON)[0].resolved is True
    assert store.resolve_report(SEASON, "no-such-report") is False


class TestRefreshWrites:
    def test_stale_displays_skips_fresh_ones_notes_and_retired_ones(self, store: Store):
        old = Coordinates(22.07, -159.32, NOW - timedelta(days=26))
        store.create_display(SEASON, _display(PLACE_ID, 1, old), _note(PLACE_ID))
        store.create_display(SEASON, _display(OTHER_PLACE_ID), None)
        store.create_display(SEASON, _display("ChIJretiredPlace01", coords=None), None)
        stale = store.stale_displays(SEASON, NOW - timedelta(days=25))
        assert [d.place_id for d in stale] == [PLACE_ID]
        assert stale[0].coords == old

    def test_update_coordinates_only_replaces_what_was_read(self, store: Store):
        store.create_display(SEASON, _display(), None)
        later = Coordinates(22.08, -159.33, NOW + timedelta(days=26))
        assert store.update_coordinates(SEASON, PLACE_ID, later, previous=NOW) is True
        display = store.get_display(SEASON, PLACE_ID)
        assert display is not None
        assert display.coords == later
        # A second writer that read the old value loses.
        assert store.update_coordinates(SEASON, PLACE_ID, COORDS, previous=NOW) is False
        assert store.update_coordinates(SEASON, OTHER_PLACE_ID, COORDS, previous=NOW) is False

    def test_retire_hides_and_removes_coordinates(self, store: Store):
        store.create_display(SEASON, _display(), None)
        assert store.retire_display(SEASON, PLACE_ID, previous=NOW) is True
        display = store.get_display(SEASON, PLACE_ID)
        assert display is not None
        assert display.status is Visibility.HIDDEN
        assert display.coords is None
        assert display.map_coords() is None
        assert store.retire_display(SEASON, PLACE_ID, previous=NOW) is False
        assert [e.display.place_id for e in store.season_entries(SEASON)] == [PLACE_ID]

    def test_partial_coordinates_are_a_data_error(self, store: Store):
        store.create_display(SEASON, _display(), None)
        store._client.update_item(  # noqa: SLF001 -- corrupt the item directly
            TableName=TABLE,
            Key={"PK": {"S": season_pk(SEASON)}, "SK": {"S": display_sk(PLACE_ID)}},
            UpdateExpression="REMOVE lat",
        )
        with pytest.raises(StoreDataError, match="coordinate"):
            store.get_display(SEASON, PLACE_ID)


class TestDeletes:
    def test_delete_display_removes_its_notes_but_not_a_longer_place_id(self, store: Store):
        store.create_display(SEASON, _display(PLACE_ID, 1), _note(PLACE_ID))
        store.add_note(SEASON, _note(PLACE_ID, "Second"), max_notes=5)
        longer = PLACE_ID + "X"
        store.create_display(SEASON, _display(longer, 1), _note(longer, "other"))
        assert store.delete_display(SEASON, PLACE_ID) == 3
        assert store.display_entry(SEASON, PLACE_ID) is None
        assert store.display_entry(SEASON, longer) is not None
        assert store.delete_display(SEASON, PLACE_ID) == 0

    def test_delete_note_lowers_the_count(self, store: Store):
        note = _note()
        store.create_display(SEASON, _display(note_count=1), note)
        assert store.delete_note(SEASON, PLACE_ID, note.note_id) is True
        entry = store.display_entry(SEASON, PLACE_ID)
        assert entry is not None
        assert entry.notes == ()
        assert entry.display.note_count == 0
        assert store.delete_note(SEASON, PLACE_ID, note.note_id) is False


def test_block_list(store: Store):
    assert store.is_blocked("a" * 32) is False
    store.put_block(Block("a" * 32, "spam", NOW))
    assert store.is_blocked("a" * 32) is True
    assert store.blocks() == [Block("a" * 32, "spam", NOW)]
    assert store.delete_block("a" * 32) is True
    assert store.delete_block("a" * 32) is False
    assert store.blocks() == []
