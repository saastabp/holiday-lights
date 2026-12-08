"""The owner CLI: hide and unhide, and listing open reports."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from holiday_lights.store import Display, Report, Store, Visibility, new_item_id
from scripts.moderate import CliError, _list_reports, _set_visibility, build_parser
from tests.conftest import PLACE_ID

NOW = datetime(2026, 12, 10, tzinfo=UTC)


def test_hide_and_unhide_display(store: Store, capsys):
    display = Display(PLACE_ID, 22.07, -159.32, NOW, Visibility.VISIBLE, 0, 0, NOW, "c")
    store.create_display(2026, display, None)
    _set_visibility(store, 2026, "display", [PLACE_ID], Visibility.HIDDEN)
    assert store.get_display(2026, PLACE_ID).status is Visibility.HIDDEN  # type: ignore[union-attr]
    _set_visibility(store, 2026, "display", [PLACE_ID], Visibility.VISIBLE)
    assert "is now visible" in capsys.readouterr().out
    with pytest.raises(CliError):
        _set_visibility(store, 2026, "note", [PLACE_ID], Visibility.HIDDEN)
    with pytest.raises(CliError):
        _set_visibility(store, 2026, "display", ["ChIJunknownPlace01"], Visibility.HIDDEN)


def test_list_reports(store: Store, capsys):
    _list_reports(store, 2026, show_all=False)
    assert "No open reports" in capsys.readouterr().out
    store.put_report(Report(new_item_id(NOW), 2026, PLACE_ID, "display", None, "my_home", "Mine", NOW, "c"))
    _list_reports(store, 2026, show_all=False)
    out = capsys.readouterr().out
    assert "my_home" in out
    assert "Mine" in out


def test_parser_requires_stage():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["reports"])
    args = build_parser().parse_args(["--stage", "dev", "hide", "note", PLACE_ID, "note-id-0001"])
    assert args.ids == [PLACE_ID, "note-id-0001"]
