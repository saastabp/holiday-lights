"""The side-by-side screening run, with fake Claude clients (no network, no cost)."""

from __future__ import annotations

import argparse
import base64
import json
import re
from pathlib import Path
from typing import Any

import pytest

from holiday_lights.config import load_shared_settings
from holiday_lights.images import SCREENING_MAX_EDGE_PX
from holiday_lights.screening import ClaudeScreener, Screener
from holiday_lights.screening_outcomes import Basis, Decision
from scripts.claude_runs import RunError, Usage, cost_usd
from scripts.compare_models import (
    BROWSER_QUALITIES,
    DEFAULT_MODELS,
    Outcome,
    PhotoResult,
    browser_jpeg,
    build_parser,
    expected_decision,
    find_photos,
    report,
    run,
)
from tests.claude_fakes import FakeClient, FakeMessages, message
from tests.conftest import REPO_ROOT
from tests.images import jpeg, opened, png
from tests.test_screening import answer

LIMITS = load_shared_settings().limits
PERCENT = 100
HAIKU, OPUS = DEFAULT_MODELS
USAGE = Usage(latency_ms=3000, input_tokens=1600, output_tokens=100)
BY_FOLDER = "By folder (photos matching the folder's label):"


def write_photos(folder: Path) -> None:
    """One photo in a folder labeled for approval, one loose and unlabeled, and files that aren't photos."""
    labeled = folder / "approve_display"
    labeled.mkdir()
    (labeled / "house.jpg").write_bytes(jpeg(4000, 3000, gps=True))
    (folder / "yard.png").write_bytes(png(800, 600))
    (folder / "manifest.csv").write_text("file,expected", encoding="utf-8")
    hidden = folder / ".cache"
    hidden.mkdir()
    (hidden / "thumb.jpg").write_bytes(jpeg(64, 64))


def outcome(model: str, decision: Decision, basis: Basis = Basis.MODEL) -> Outcome:
    return Outcome(model, decision, basis, ("a reason",), None, USAGE if basis is Basis.MODEL else None)


def args_for(folder: Path, *extra: str) -> argparse.Namespace:
    return build_parser().parse_args([str(folder), *extra])


def fake_screener(reply_decision: str) -> tuple[Screener, FakeMessages]:
    messages = FakeMessages(message(answer(decision=reply_decision)))
    return ClaudeScreener(FakeClient(messages), "fake-model"), messages  # type: ignore[arg-type]


def test_the_first_default_model_is_the_one_production_uses():
    template = (REPO_ROOT / "infra" / "stack.yaml").read_text(encoding="utf-8")
    match = re.search(r"^\s+Screening:\n(?:\s+#.*\n)*\s+Model: (\S+)$", template, re.MULTILINE)
    assert match is not None
    assert DEFAULT_MODELS[0] == match.group(1)


def test_photos_are_encoded_at_the_browsers_qualities():
    source = (REPO_ROOT / "frontend" / "js" / "photos.js").read_text(encoding="utf-8")
    match = re.search(r"^const JPEG_QUALITIES = \[([^\]]*)\];", source, re.MULTILINE)
    assert match is not None
    browser = tuple(round(float(value) * PERCENT) for value in match.group(1).split(","))
    assert browser == BROWSER_QUALITIES


def test_photos_are_found_with_their_folders_labels_and_capped(tmp_path: Path):
    write_photos(tmp_path)
    unlabeled = tmp_path / "holiday_extras"
    unlabeled.mkdir()
    (unlabeled / "tree.jpg").write_bytes(jpeg(64, 64))
    found = find_photos(tmp_path, 10)
    names = ["approve_display/house.jpg", "holiday_extras/tree.jpg", "yard.png"]
    assert [photo.name for photo in found] == names
    assert [photo.folder for photo in found] == ["approve_display", "holiday_extras", None]
    assert [photo.expected for photo in found] == [Decision.APPROVE, None, None]
    assert found[0].path == tmp_path / "approve_display" / "house.jpg"
    with pytest.raises(RunError, match="more than --max-photos 1"):
        find_photos(tmp_path, 1)
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(RunError, match="no .* files"):
        find_photos(empty, 10)
    with pytest.raises(RunError, match="not a folder"):
        find_photos(tmp_path / "missing", 10)


def test_a_camera_photo_is_shrunk_as_the_browser_would(tmp_path: Path):
    path = tmp_path / "big.jpg"
    path.write_bytes(jpeg(4000, 3000, gps=True))
    upload = browser_jpeg(path, LIMITS)
    image = opened(upload)
    assert max(image.size) == LIMITS.photo_max_edge_px
    assert len(upload) <= LIMITS.photo_max_bytes
    assert not image.getexif()
    bad = tmp_path / "bad.jpg"
    bad.write_bytes(b"not an image")
    with pytest.raises(RunError, match="can't be opened"):
        browser_jpeg(bad, LIMITS)


def test_run_asks_first_and_sends_nothing_on_no(tmp_path: Path):
    write_photos(tmp_path)
    screener, messages = fake_screener("approve")
    asked: list[str] = []

    def refuse(question: str) -> bool:
        asked.append(question)
        return False

    with pytest.raises(RunError, match="cancelled"):
        run(args_for(tmp_path), lambda model: screener, refuse)
    assert messages.calls == []
    (question,) = asked
    assert "2 photos" in question
    assert "4 calls" in question
    assert "$" in question


def test_a_missing_out_folder_is_refused_before_anything_is_sent(tmp_path: Path):
    write_photos(tmp_path)
    screener, messages = fake_screener("approve")
    args = args_for(tmp_path, "--yes", "--out", str(tmp_path / "missing" / "r.json"))
    with pytest.raises(RunError, match="--out"):
        run(args, lambda model: screener, lambda question: True)
    assert messages.calls == []


def test_run_screens_every_photo_with_every_model_as_production_does(tmp_path: Path, capsys):
    write_photos(tmp_path)
    haiku, haiku_calls = fake_screener("approve")
    opus, opus_calls = fake_screener("review")
    screeners = {"claude-haiku-5-5": haiku, "claude-opus-5-5": opus}
    out = tmp_path / "results.json"

    results = run(args_for(tmp_path, "--out", str(out)), lambda model: screeners[model], lambda q: True)

    assert [result.name for result in results] == ["approve_display/house.jpg", "yard.png"]
    assert [result.expected for result in results] == [Decision.APPROVE, None]
    assert len(haiku_calls.calls) == len(opus_calls.calls) == 2
    # Claude sees the processor's screening-size JPEG, as in production.
    source = haiku_calls.calls[0]["messages"][0]["content"][0]["source"]
    assert source["media_type"] == "image/jpeg"
    first = results[0]
    assert not first.agree
    assert [outcome.decision for outcome in first.outcomes] == [Decision.APPROVE, Decision.REVIEW]
    # Usage comes from the screener's own log line (the fake reply reports 2000 in / 300 out).
    assert first.outcomes[0].usage is not None
    assert (first.outcomes[0].usage.input_tokens, first.outcomes[0].usage.output_tokens) == (2000, 300)
    printed = capsys.readouterr().out
    assert "Agreed on 0 of 2 photos." in printed
    assert "≠  ✗ expected approve" in printed
    assert f"{OPUS}: 0 of 1 match" in printed
    lines = printed.splitlines()
    folder_row = lines[lines.index(BY_FOLDER) + 2]
    assert folder_row.split() == ["approve_display", "1/1", "0/1"]
    saved: Any = json.loads(out.read_text(encoding="utf-8"))
    assert saved[0]["outcomes"][1]["decision"] == "review"
    assert [photo["expected"] for photo in saved] == ["approve", None]
    assert [photo["folder"] for photo in saved] == ["approve_display", None]


def test_the_screening_jpeg_is_the_processor_size(tmp_path: Path):
    write_photos(tmp_path)
    screener, messages = fake_screener("approve")
    run(args_for(tmp_path, "--yes"), lambda model: screener, lambda q: True)
    data = base64.standard_b64decode(messages.calls[0]["messages"][0]["content"][0]["source"]["data"])
    assert max(opened(data).size) == SCREENING_MAX_EDGE_PX


@pytest.mark.parametrize(
    ("folder_name", "expected"),
    [
        ("approve_display", Decision.APPROVE),
        ("approve_people_background", Decision.APPROVE),
        ("Review_people_main", Decision.REVIEW),
        ("reject_unusable", Decision.REJECT),
        ("reject", Decision.REJECT),
        ("approved_houses", None),
        ("holiday_extras", None),
    ],
)
def test_a_label_comes_from_the_start_of_the_folder_name(folder_name: str, expected: Decision | None):
    assert expected_decision(folder_name) is expected


def test_report_counts_agreement_decisions_and_cost():
    failed = outcome(HAIKU, Decision.REVIEW, Basis.FAILED)
    results = [
        PhotoResult("same.jpg", (outcome(HAIKU, Decision.APPROVE), outcome(OPUS, Decision.APPROVE))),
        PhotoResult("differ.jpg", (outcome(HAIKU, Decision.APPROVE), outcome(OPUS, Decision.REJECT))),
        PhotoResult("failed.jpg", (failed, outcome(OPUS, Decision.REVIEW))),
    ]
    lines = report(results, DEFAULT_MODELS)
    text = "\n".join(lines)
    assert "Agreed on 2 of 3 photos." in text
    assert "differ.jpg (expected: unlabeled)" in text
    assert "same.jpg" not in text
    assert "Against your labels" not in text
    # The row for the photos the first model approved: one each approved and rejected by the second.
    rows = [words for words in map(str.split, lines) if words[:1] == ["approve"] and words[1].isdigit()]
    assert rows[0][1:] == ["1", "1", "0"]
    haiku_line = lines[lines.index("Per model:") + 1]
    assert haiku_line.strip().startswith(f"{HAIKU}:")
    assert "2 answers, 1 without a model answer" in haiku_line
    assert f"${cost_usd(HAIKU, 3200, 200):.4f}" in haiku_line
    assert cost_usd("unknown-model", 1, 1) is None


def test_report_scores_each_model_against_the_labels_and_lists_shared_misses():
    approve, review = Decision.APPROVE, Decision.REVIEW
    people, display = "review_people_main", "approve_display"

    def both(haiku: Decision, opus: Decision) -> tuple[Outcome, Outcome]:
        return outcome(HAIKU, haiku), outcome(OPUS, opus)

    results = [
        # Both models agree, and both are wrong: only the label shows it.
        PhotoResult(f"{people}/both-wrong.jpg", both(approve, approve), review, people),
        PhotoResult(f"{people}/right.jpg", both(review, review), review, people),
        PhotoResult(f"{display}/strict.jpg", both(review, approve), approve, display),
        PhotoResult("unlabeled.jpg", both(review, review)),
    ]
    lines = report(results, DEFAULT_MODELS)
    text = "\n".join(lines)
    assert "Against your labels (3 of 4 photos labeled):" in text
    assert f"{HAIKU}: 1 of 3 match; 1 approved against your label" in text
    assert f"{OPUS}: 2 of 3 match; 1 approved against your label" in text
    assert f"{people}/both-wrong.jpg (expected: review)" in text
    assert f"{display}/strict.jpg (expected: approve)" in text
    assert "right.jpg (expected" not in text
    assert "unlabeled.jpg" not in text
    start = lines.index(f"  {people}/both-wrong.jpg (expected: review)")
    assert all(line.endswith("✗") for line in lines[start + 1 : start + 3])
    # Per folder, in name order: the display photo Haiku held back, and the people photo both approved.
    table = lines.index(BY_FOLDER)
    assert lines[table + 1].split() == [HAIKU, OPUS]
    assert [line.split() for line in lines[table + 2 : table + 4]] == [
        [display, "0/1", "1/1"],
        [people, "1/2", "1/2"],
    ]
