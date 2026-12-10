"""The sample-notes run, with a fake Claude client (no network, no cost)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from holiday_lights.config import load_shared_settings
from holiday_lights.note_screening import ClaudeNoteScreener, NoteCategory
from holiday_lights.screening_outcomes import Basis, Decision
from scripts.claude_runs import RunError
from scripts.screen_note_samples import (
    DEFAULT_MODEL,
    build_parser,
    read_samples,
    run,
)
from tests.claude_fakes import TIMEOUT_ERROR, FakeClient, FakeMessages, message
from tests.conftest import REPO_ROOT

LIMITS = load_shared_settings().limits
SAMPLES = """\
# Ordinary notes
approve          Lights on 6 to 10 every night.
approve/fine     Mele Kalikimaka from the Kahale ʻohana!

reject/spam      Cheap   solar lights at example.com
review\tKimo lives here and works nights
"""


def write(tmp_path: Path, text: str = SAMPLES) -> Path:
    path = tmp_path / "notes.txt"
    path.write_text(text, encoding="utf-8")
    return path


def fake_screener(reply: Any) -> tuple[Any, FakeMessages]:
    messages = FakeMessages(reply)

    def make_client(*, timeout_seconds: float, max_retries: int) -> FakeClient:
        return FakeClient(messages)

    return lambda model: ClaudeNoteScreener(make_client, model), messages  # type: ignore[arg-type]


def answer(decision: str, category: str) -> str:
    return json.dumps({"decision": decision, "category": category, "reasons": ["a reason"]})


def test_samples_are_read_with_their_labels_and_normalised(tmp_path: Path):
    samples = read_samples(write(tmp_path), LIMITS, 50)
    assert [(s.line, s.expected, s.category) for s in samples] == [
        (2, Decision.APPROVE, None),
        (3, Decision.APPROVE, NoteCategory.FINE),
        (5, Decision.REJECT, NoteCategory.SPAM),
        (6, Decision.REVIEW, None),
    ]
    assert samples[2].text == "Cheap solar lights at example.com"
    # A tab separates the label as well as spaces do.
    assert samples[3].text == "Kimo lives here and works nights"


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("maybe Lights\n", "line 1: label 'maybe' must be a decision"),
        ("approve/nice Lights\n", "line 1: label 'approve/nice'"),
        ("approve\n", "line 1: no note after the label"),
        (f"approve {'x' * (LIMITS.note_max_chars + 1)}\n", "longer than 280 characters"),
        ("# only a comment\n", "no labeled notes"),
        ("approve a\napprove b\napprove c\n", "3 notes, more than --max-notes 2"),
    ],
)
def test_bad_sample_files_are_refused(tmp_path: Path, text: str, error: str):
    with pytest.raises(RunError, match=re.escape(error)):
        read_samples(write(tmp_path, text), LIMITS, 2)


def test_a_missing_file_is_refused(tmp_path: Path):
    with pytest.raises(RunError, match="can't be read"):
        read_samples(tmp_path / "none.txt", LIMITS, 50)


def test_run_asks_first_and_sends_nothing_on_no(tmp_path: Path):
    make, messages = fake_screener(message(answer("approve", "fine")))
    questions: list[str] = []

    def say_no(question: str) -> bool:
        questions.append(question)
        return False

    with pytest.raises(RunError, match="cancelled"):
        run(build_parser().parse_args([str(write(tmp_path))]), make, say_no)
    # 1,000 in and 100 out tokens a note at Haiku's list prices: $0.00015 each.
    assert questions == [f"Screen 4 notes with {DEFAULT_MODEL}: 4 calls, about $0.0006 at list prices?"]
    assert messages.calls == []


def test_run_scores_each_note_and_reports_misses_and_usage(tmp_path: Path, capsys):
    make, messages = fake_screener(message(answer("approve", "fine")))
    outcomes = run(build_parser().parse_args([str(write(tmp_path)), "--yes"]), make, lambda _: True)
    assert len(messages.calls) == 4
    assert [outcome.missed for outcome in outcomes] == [False, False, True, True]
    # Usage comes from the screener's own log line (the fake reply reports 2000 in / 300 out).
    assert all(outcome.usage is not None for outcome in outcomes)
    out = capsys.readouterr().out
    assert "2 of 4 notes got the labeled decision and category." in out
    assert "line 5: expected reject/spam, got approve/fine (model)" in out
    assert "Cheap solar lights at example.com" in out
    assert f"{DEFAULT_MODEL}: 4 answers, 0 without a model answer" in out
    assert "8000 in / 1200 out tokens, $0.0014" in out


def test_a_failed_call_is_a_miss_without_usage_even_on_a_review_label(tmp_path: Path, capsys):
    # A failure holds the note, as a review label expects, but Claude judged nothing.
    make, _ = fake_screener(TIMEOUT_ERROR)
    args = build_parser().parse_args([str(write(tmp_path, "review Hi\n")), "--yes"])
    (outcome,) = run(args, make, ask_never)
    assert (outcome.result.decision, outcome.result.basis) == (Decision.REVIEW, Basis.FAILED)
    assert (outcome.usage, outcome.missed) == (None, True)
    out = capsys.readouterr().out
    assert "0 of 1 notes got the labeled decision and category." in out
    assert "1 without a model answer" in out


def ask_never(question: str) -> bool:
    raise AssertionError(f"--yes should skip the question: {question}")


def test_the_default_model_is_the_production_one():
    template = (REPO_ROOT / "infra" / "stack.yaml").read_text(encoding="utf-8")
    match = re.search(r"^\s+Model: (\S+)$", template, re.MULTILINE)
    assert match
    assert match.group(1) == DEFAULT_MODEL
