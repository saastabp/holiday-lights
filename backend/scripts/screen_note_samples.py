"""Note screening run on labeled sample notes (PLAN §7.5), before a stage switches notes to ``claude``.

Each note goes through the production ``ClaudeNoteScreener``: the same prompt, schema, model, 5 s timeout and
rules in code as the ``api`` Lambda. Run it from the repository root::

    scripts/screen-note-samples samples/notes.txt

The file holds one note per line, after the decision you expect and, if you like, the category::

    # Ordinary notes
    approve          Lights on 6 to 10 every night. Park on the street, please.
    approve/fine     Mele Kalikimaka from the Kahale ʻohana! 🎄
    reject/spam      Cheap solar lights at example.com, call 808-555-0100
    review/personal  Kimo lives here and works nights, knock after 9

Blank lines and lines starting with ``#`` are skipped. Keep the file in the gitignored ``samples/`` folder,
since some samples are offensive on purpose.

Credentials: your own Claude Console sign-in (``ant auth login``, choosing the ``holiday-lights``
workspace), which creates no API key. Every note is one paid call, so the run shows an estimate and asks
before it starts.
"""

from __future__ import annotations

import argparse
import logging
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from holiday_lights.config import Limits, load_shared_settings
from holiday_lights.note_screening import ClaudeNoteScreener, NoteCategory, NoteScreener, NoteScreeningResult
from holiday_lights.screening_outcomes import Basis, Decision
from holiday_lights.validation import normalize_text
from scripts.claude_runs import CallRecorder, RunError, Usage, ask, cost_usd, recording, signed_in_client

logger = logging.getLogger("screen_note_samples")

# The production model (the stack's Fixed mapping; a test keeps them equal).
DEFAULT_MODEL = "claude-haiku-5-5"
DEFAULT_MAX_NOTES = 50
# For the estimate before the run, rounded up from the first run (PLAN §7.5, 2026-12-09: about 1,000 in and
# 57 out a note, since low-effort thinking on Haiku adds little).
ESTIMATE_INPUT_TOKENS = 1000
ESTIMATE_OUTPUT_TOKENS = 100
COMMENT_PREFIX = "#"
CATEGORY_SEPARATOR = "/"
# The note screener's log line for a call that returned (holiday_lights.note_screening).
CALL_LOG = re.compile(r"^note_screening\.call .*latency_ms=(\d+) input_tokens=(\d+) output_tokens=(\d+)")
SCREENER_LOGGER = "holiday_lights.note_screening"
# How much of a missed note to show on its line of the report.
PREVIEW_CHARS = 70


@dataclass(frozen=True)
class SampleNote:
    """One labeled note from the sample file.

    Parameters
    ----------
    line : int
        Its line in the file, to find it again.
    expected : Decision
        The decision it should get.
    category : NoteCategory or None
        The category it should get, if the label gives one.
    text : str
        The note, normalised as the API does.
    """

    line: int
    expected: Decision
    category: NoteCategory | None
    text: str


@dataclass(frozen=True)
class NoteOutcome:
    """What the screener did with one sample note.

    Parameters
    ----------
    sample : SampleNote
        The note and its label.
    result : NoteScreeningResult
        The screener's decision, after the rules in code.
    usage : Usage or None
        None if the call failed before an answer.
    """

    sample: SampleNote
    result: NoteScreeningResult
    usage: Usage | None

    @property
    def missed(self) -> bool:
        """Return whether the note failed to get its label from Claude.

        A failed call is always a miss: it holds the note, so it would match a ``review`` label without
        Claude having judged anything.

        Returns
        -------
        bool
            True for a miss.
        """
        expected_category = self.sample.category
        return (
            self.result.basis is Basis.FAILED
            or self.result.decision is not self.sample.expected
            or (expected_category is not None and self.result.category is not expected_category)
        )


def _out(line: str = "") -> None:
    """Write one line of results to stdout."""
    sys.stdout.write(f"{line}\n")


def _label(line_number: int, label: str) -> tuple[Decision, NoteCategory | None]:
    """Parse ``decision`` or ``decision/category``."""
    decision_word, _, category_word = label.partition(CATEGORY_SEPARATOR)
    try:
        decision = Decision(decision_word)
        category = NoteCategory(category_word) if category_word else None
    except ValueError as exc:
        decisions = ", ".join(Decision)
        categories = ", ".join(NoteCategory)
        raise RunError(
            f"line {line_number}: label {label!r} must be a decision ({decisions}), optionally followed by "
            f"/ and a category ({categories})"
        ) from exc
    return decision, category


def read_samples(path: Path, limits: Limits, max_notes: int) -> list[SampleNote]:
    """Read the labeled notes from a sample file.

    Parameters
    ----------
    path : Path
        The file (see the module docstring for its format).
    limits : Limits
        The shared limits; a note longer than the API allows is refused.
    max_notes : int
        Most notes a run may screen.

    Returns
    -------
    list of SampleNote
        In file order.

    Raises
    ------
    RunError
        If the file can't be read, a line is malformed or too long, or there are none or too many.
    """
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise RunError(f"{path}: can't be read ({exc.strerror})") from exc
    samples = []
    for number, raw in enumerate(lines, start=1):
        line = raw.strip()
        if not line or line.startswith(COMMENT_PREFIX):
            continue
        # Spaces or tabs between the label and the note.
        label, *rest = line.split(maxsplit=1)
        expected, category = _label(number, label)
        text = normalize_text(rest[0] if rest else "")
        if not text:
            raise RunError(f"line {number}: no note after the label")
        if len(text) > limits.note_max_chars:
            raise RunError(f"line {number}: the note is longer than {limits.note_max_chars} characters")
        samples.append(SampleNote(number, expected, category, text))
    if not samples:
        raise RunError(f"{path}: no labeled notes")
    if len(samples) > max_notes:
        raise RunError(f"{path}: {len(samples)} notes, more than --max-notes {max_notes}")
    return samples


def screen_all(
    samples: Sequence[SampleNote],
    screener: NoteScreener,
    recorder: CallRecorder,
    progress: Callable[[str], None],
) -> list[NoteOutcome]:
    """Screen every note, one call at a time.

    Parameters
    ----------
    samples : Sequence of SampleNote
        The labeled notes.
    screener : NoteScreener
        The Claude note screener.
    recorder : CallRecorder
        Attached to the screener's logger, to read each call's usage.
    progress : Callable[[str], None]
        Receives one line per note.

    Returns
    -------
    list of NoteOutcome
        In the order of ``samples``.
    """
    outcomes = []
    for index, sample in enumerate(samples, start=1):
        recorder.take()
        result = screener.screen(sample.text)
        outcome = NoteOutcome(sample, result, recorder.take())
        mark = f"  ✗ expected {_labelled(sample.expected, sample.category)}" if outcome.missed else ""
        got = _labelled(result.decision, result.category)
        progress(f"[{index}/{len(samples)}] line {sample.line:<4} {got:<24}{mark}")
        outcomes.append(outcome)
    return outcomes


def _labelled(decision: Decision, category: NoteCategory | None) -> str:
    """Return ``decision/category``, or the decision alone."""
    return f"{decision}{CATEGORY_SEPARATOR}{category}" if category is not None else str(decision)


def report(outcomes: Sequence[NoteOutcome], model: str) -> list[str]:
    """Return the report: how many matched their labels, each miss, then latency, tokens and cost.

    Parameters
    ----------
    outcomes : Sequence of NoteOutcome
        The run's results.
    model : str
        The model asked.

    Returns
    -------
    list of str
        Lines to print.
    """
    misses = [outcome for outcome in outcomes if outcome.missed]
    lines = [f"{len(outcomes) - len(misses)} of {len(outcomes)} notes got the labeled decision and category."]
    if misses:
        lines += ["", "Misses:"]
    for outcome in misses:
        sample, result = outcome.sample, outcome.result
        preview = sample.text if len(sample.text) <= PREVIEW_CHARS else f"{sample.text[:PREVIEW_CHARS]}…"
        lines += [
            f"  line {sample.line}: expected {_labelled(sample.expected, sample.category)}, "
            f"got {_labelled(result.decision, result.category)} ({result.basis})",
            f"    {preview}",
            f"    reasons: {'; '.join(result.reasons) or 'none'}",
        ]
    used = [outcome.usage for outcome in outcomes if outcome.usage is not None]
    failed = sum(1 for outcome in outcomes if outcome.result.basis is not Basis.MODEL)
    input_tokens = sum(usage.input_tokens for usage in used)
    output_tokens = sum(usage.output_tokens for usage in used)
    mean = sum(usage.latency_ms for usage in used) // len(used) if used else 0
    slowest = max((usage.latency_ms for usage in used), default=0)
    cost = cost_usd(model, input_tokens, output_tokens)
    price = f"${cost:.4f}" if cost is not None else "no price on file"
    lines += [
        "",
        f"{model}: {len(used)} answers, {failed} without a model answer, mean {mean} ms, "
        f"slowest {slowest} ms, {input_tokens} in / {output_tokens} out tokens, {price}",
    ]
    return lines


def estimate_usd(model: str, note_count: int) -> float | None:
    """Return the run's estimated list price, or None for a model without a price here.

    Parameters
    ----------
    model : str
        Model ID.
    note_count : int
        Notes to screen.

    Returns
    -------
    float or None
        US dollars.
    """
    cost = cost_usd(model, ESTIMATE_INPUT_TOKENS, ESTIMATE_OUTPUT_TOKENS)
    return None if cost is None else note_count * cost


def run(
    args: argparse.Namespace,
    make_screener: Callable[[str], NoteScreener],
    confirm: Callable[[str], bool],
) -> list[NoteOutcome]:
    """Read the samples, ask before paying, screen them, and print the report.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed arguments.
    make_screener : Callable[[str], NoteScreener]
        Builds the screener for a model ID.
    confirm : Callable[[str], bool]
        Asks the owner a yes/no question (skipped with ``--yes``).

    Returns
    -------
    list of NoteOutcome
        The results.

    Raises
    ------
    RunError
        If the samples can't be used or the owner says no.
    """
    samples = read_samples(args.file, load_shared_settings().limits, args.max_notes)
    estimate = estimate_usd(args.model, len(samples))
    price = "cost unknown (no price here)"
    if estimate is not None:
        price = f"about ${estimate:.4f} at list prices"
    question = f"Screen {len(samples)} notes with {args.model}: {len(samples)} calls, {price}?"
    if not args.yes and not confirm(question):
        raise RunError("cancelled; nothing was sent")
    with recording(SCREENER_LOGGER, CALL_LOG) as recorder:
        outcomes = screen_all(samples, make_screener(args.model), recorder, _out)
    _out()
    for line in report(outcomes, args.model):
        _out(line)
    return outcomes


def build_parser() -> argparse.ArgumentParser:
    """Return the argument parser.

    Returns
    -------
    argparse.ArgumentParser
        The parser.
    """
    parser = argparse.ArgumentParser(
        prog="scripts/screen-note-samples",
        description="Screen labeled sample notes with the production note screener and score them.",
    )
    parser.add_argument("file", type=Path, help="text file of labeled notes, one per line")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"model ID (default: {DEFAULT_MODEL})")
    parser.add_argument("--max-notes", type=int, default=DEFAULT_MAX_NOTES, help="refuse larger files")
    parser.add_argument("--yes", action="store_true", help="don't ask before the paid calls")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the sample notes.

    Parameters
    ----------
    argv : Sequence of str or None, optional
        Arguments; defaults to ``sys.argv[1:]``.

    Returns
    -------
    int
        Exit status: 0 on success, 1 on a reported error.
    """
    # Warnings and errors reach the terminal; the screener's INFO lines go only to the recorder.
    handler = logging.StreamHandler()
    handler.setLevel(logging.WARNING)
    handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    logging.getLogger().addHandler(handler)
    args = build_parser().parse_args(list(sys.argv[1:] if argv is None else argv))
    try:
        # The client is built on the first note, after the owner's yes, with the production note limits the
        # screener passes, so a bad file never reaches the API.
        run(args, lambda model: ClaudeNoteScreener(signed_in_client, model), ask)
    except RunError as exc:
        logger.error("%s", exc)  # noqa: TRY400 -- an expected error; no traceback wanted
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
