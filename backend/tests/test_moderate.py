"""The owner CLI, run against a moto table: reports, show, hide and unhide, delete, and blocks."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from holiday_lights.store import Coordinates, Display, Note, Report, Store, Visibility, new_item_id
from scripts.moderate import CliError, build_parser, run
from tests.conftest import PLACE_ID

NOW = datetime(2026, 12, 10, tzinfo=UTC)
SEASON = "2026"
CLIENT = "0123456789abcdef0123456789abcdef"


def moderate(store: Store, *args: str) -> None:
    run(store, ["--stage", "dev", "--season", SEASON, *args])


def _add(store: Store, note_text: str | None = None) -> Note | None:
    note = Note(new_item_id(NOW), PLACE_ID, note_text, Visibility.VISIBLE, NOW, CLIENT) if note_text else None
    coords = Coordinates(22.07, -159.32, NOW)
    display = Display(PLACE_ID, coords, Visibility.VISIBLE, 1 if note else 0, 0, NOW, CLIENT)
    store.create_display(2026, display, note)
    return note


def test_hide_and_unhide_display(store: Store, capsys):
    _add(store)
    moderate(store, "hide", "display", PLACE_ID)
    assert store.get_display(2026, PLACE_ID).status is Visibility.HIDDEN  # type: ignore[union-attr]
    moderate(store, "unhide", "display", PLACE_ID)
    assert "is now visible" in capsys.readouterr().out
    with pytest.raises(CliError, match="two arguments"):
        moderate(store, "hide", "note", PLACE_ID)
    with pytest.raises(CliError, match="no display"):
        moderate(store, "hide", "display", "ChIJunknownPlace01")


def test_a_retired_display_cannot_be_shown_again(store: Store):
    _add(store)
    store.retire_display(2026, PLACE_ID, previous=NOW)
    with pytest.raises(CliError, match="no coordinates"):
        moderate(store, "unhide", "display", PLACE_ID)


def test_reports_and_resolve(store: Store, capsys):
    moderate(store, "reports")
    assert "No open reports" in capsys.readouterr().out
    report = Report(new_item_id(NOW), 2026, PLACE_ID, "display", None, "my_home", "Mine", NOW, CLIENT)
    store.put_report(report)
    moderate(store, "reports")
    out = capsys.readouterr().out
    assert report.report_id in out
    assert "my_home" in out
    assert f"reporter={CLIENT}" in out
    moderate(store, "resolve", report.report_id)
    moderate(store, "reports")
    assert "No open reports" in capsys.readouterr().out
    with pytest.raises(CliError, match="no report"):
        moderate(store, "resolve", "missing")


def test_show_lists_notes_with_their_authors(store: Store, capsys):
    note = _add(store, "Big tree")
    assert note is not None
    moderate(store, "show", PLACE_ID)
    out = capsys.readouterr().out
    assert f"note {note.note_id}" in out
    assert "Big tree" in out
    assert f"by={CLIENT}" in out
    with pytest.raises(CliError, match="no display"):
        moderate(store, "show", "ChIJunknownPlace01")


def test_delete_asks_first(store: Store, monkeypatch, capsys):
    note = _add(store, "Big tree")
    assert note is not None
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    with pytest.raises(CliError, match="cancelled"):
        moderate(store, "delete", "note", PLACE_ID, note.note_id)
    assert store.display_entry(2026, PLACE_ID).notes  # type: ignore[union-attr]
    monkeypatch.setattr("builtins.input", lambda prompt: "y")
    moderate(store, "delete", "note", PLACE_ID, note.note_id)
    assert store.display_entry(2026, PLACE_ID).notes == ()  # type: ignore[union-attr]
    moderate(store, "delete", "display", PLACE_ID, "--yes")
    assert store.display_entry(2026, PLACE_ID) is None
    assert "Deleted display" in capsys.readouterr().out
    with pytest.raises(CliError, match="no display"):
        moderate(store, "delete", "display", PLACE_ID, "--yes")


def test_block_unblock_and_list(store: Store, capsys):
    moderate(store, "block", CLIENT, "--reason", "spam notes")
    assert store.is_blocked(CLIENT)
    moderate(store, "blocks")
    assert "spam notes" in capsys.readouterr().out
    moderate(store, "unblock", CLIENT)
    assert not store.is_blocked(CLIENT)
    with pytest.raises(CliError, match="not blocked"):
        moderate(store, "unblock", CLIENT)
    with pytest.raises(CliError, match="hex"):
        moderate(store, "block", "not-a-hash", "--reason", "x")


def test_parser_requires_stage_and_a_block_reason():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["reports"])
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--stage", "dev", "block", CLIENT])
    args = build_parser().parse_args(["--stage", "dev", "hide", "note", PLACE_ID, "note-id-0001"])
    assert args.ids == [PLACE_ID, "note-id-0001"]
