"""Side-by-side screening run (PLAN §7.2): the same photos through each model, with the production request.

Each photo goes through the processor's own code: shrunk and re-encoded as the browser would, then
``process_photo`` and ``ClaudeScreener``, so only the model differs. Run it from the repository root::

    scripts/compare-models samples
    scripts/compare-models samples --out samples/results.json

Sort the photos into subfolders named for the decision you expect, then a category: ``approve_display``,
``review_people_main``, ``reject_unusable``. Each model is scored against its folder's label, overall and
per folder, so a photo both models get wrong still shows. Photos directly in the sample folder, or in a
subfolder whose name doesn't start with a decision, are only compared between the models.

Credentials: your own Claude Console sign-in (``ant auth login``, choosing the ``holiday-lights``
workspace). That creates no API key; the deployed Lambdas keep using Workload Identity Federation only.
Every photo is one paid call per model, so the run shows an estimate and asks before it starts.
"""

from __future__ import annotations

import argparse
import functools
import io
import json
import logging
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

import anthropic
from PIL import Image, ImageOps, UnidentifiedImageError

from holiday_lights.config import Limits, load_shared_settings
from holiday_lights.images import PILLOW_JPEG_FORMAT, ImageRejectedError, process_photo
from holiday_lights.screening import Basis, ClaudeScreener, Decision, Screener

logger = logging.getLogger("compare_models")

# The first is the production model (the stack's Fixed mapping; a test keeps them equal); the rest are
# compared with it.
DEFAULT_MODELS = ("claude-haiku-5-5", "claude-opus-5-5")
# List prices in US dollars per million tokens (input, output) for prompts of 100K tokens or fewer, as of
# 2026-12. Check the Claude pricing page before relying on them; an unknown model shows no cost.
PRICES_PER_MTOK: Mapping[str, tuple[float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-opus-5-5": (4.00, 20.00),
}
TOKENS_PER_MTOK = 1_000_000
# For the estimate before the run: dev's first screening used 1,580 input and 104 output tokens; the output
# figure leaves room for a model that thinks more.
ESTIMATE_INPUT_TOKENS = 1_600
ESTIMATE_OUTPUT_TOKENS = 500
DEFAULT_MAX_PHOTOS = 60
PHOTO_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp"})
# The browser's JPEG qualities, in percent: JPEG_QUALITIES in frontend/js/photos.js, which a test keeps
# equal. The second is only for a picture still too big at the first.
BROWSER_QUALITIES = (85, 70)
# Sample photos straight from a camera can pass the processor's decompression-bomb limit, which exists for
# uploads (already shrunk by the browser); this run reads only your own files.
SAMPLE_MAX_PIXELS = 200_000_000
# Room for the slower model; the production client allows 20 s.
REQUEST_TIMEOUT_SECONDS = 60.0
MAX_RETRIES = 2
CONFIRM_ANSWERS = ("y", "yes")
# The screener's log line for a call that returned (holiday_lights.screening); a test keeps this in step.
CALL_LOG = re.compile(r"^screening\.call .*latency_ms=(\d+) input_tokens=(\d+) output_tokens=(\d+)")
SCREENING_LOGGER = "holiday_lights.screening"
# Ends the expected-decision label at the start of a subfolder's name: "review_people_main".
LABEL_SEPARATOR = "_"
UNLABELED = "unlabeled"
# Hidden folders (editor or system caches) are not sample categories.
HIDDEN_PREFIX = "."
COLUMN_GAP = 2


class RunError(Exception):
    """A problem to report without a traceback."""


@dataclass(frozen=True)
class Usage:
    """What one call took and cost.

    Parameters
    ----------
    latency_ms : int
        Time for the call.
    input_tokens, output_tokens : int
        Tokens billed.
    """

    latency_ms: int
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True)
class Outcome:
    """One model's screening of one photo.

    Parameters
    ----------
    model : str
        Model ID.
    decision : Decision
        Approve, reject or review, after the production rules.
    basis : Basis
        ``model`` for an answer; ``refused`` or ``failed`` otherwise.
    reasons : tuple of str
        The model's reasons, plus any rule that changed its decision.
    caption : str or None
        Its caption, if valid.
    usage : Usage or None
        None if the call failed before an answer.
    """

    model: str
    decision: Decision
    basis: Basis
    reasons: tuple[str, ...]
    caption: str | None
    usage: Usage | None


@dataclass(frozen=True)
class SamplePhoto:
    """A sample photo to screen, with the label its folder gives it.

    Parameters
    ----------
    path : Path
        The file.
    name : str
        Its path within the sample folder, such as ``review_people_main/family.jpg``.
    folder : str or None
        Its subfolder; None for a photo directly in the sample folder.
    expected : Decision or None
        The decision the subfolder's name asks for; None if it names none.
    """

    path: Path
    name: str
    folder: str | None
    expected: Decision | None


@dataclass(frozen=True)
class PhotoResult:
    """Every model's screening of one photo.

    Parameters
    ----------
    name : str
        Its path within the sample folder.
    outcomes : tuple of Outcome
        One per model, in the order the models were given.
    expected : Decision or None, optional
        The owner's label from the photo's folder; None if it has none.
    folder : str or None, optional
        The photo's subfolder; None for a photo directly in the sample folder.
    """

    name: str
    outcomes: tuple[Outcome, ...]
    expected: Decision | None = None
    folder: str | None = None

    @property
    def agree(self) -> bool:
        """Return whether every model reached the same decision.

        Returns
        -------
        bool
            True if the decisions are all equal.
        """
        return len({outcome.decision for outcome in self.outcomes}) == 1

    def missed_label(self, outcome: Outcome) -> bool:
        """Return whether an outcome differs from the owner's label.

        Parameters
        ----------
        outcome : Outcome
            One of this photo's outcomes.

        Returns
        -------
        bool
            False for an unlabeled photo.
        """
        return self.expected is not None and outcome.decision is not self.expected

    @property
    def needs_a_look(self) -> bool:
        """Return whether the models disagree or any of them missed the label.

        Returns
        -------
        bool
            True if the photo belongs in the report's list.
        """
        return not self.agree or any(self.missed_label(outcome) for outcome in self.outcomes)


class CallRecorder(logging.Handler):
    """Keeps the latency and tokens the screener logs for each call that returns."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self._latest: Usage | None = None

    def emit(self, record: logging.LogRecord) -> None:
        """Keep the usage from a ``screening.call`` line.

        Parameters
        ----------
        record : logging.LogRecord
            Any record from the screening logger.
        """
        match = CALL_LOG.search(record.getMessage())
        if match:
            latency, input_tokens, output_tokens = (int(group) for group in match.groups())
            self._latest = Usage(latency, input_tokens, output_tokens)

    def take(self) -> Usage | None:
        """Return the usage logged since the last take, and forget it.

        Returns
        -------
        Usage or None
            None if no call returned since (it failed, or none was made).
        """
        latest, self._latest = self._latest, None
        return latest


def _out(line: str = "") -> None:
    """Write one line of results to stdout."""
    sys.stdout.write(f"{line}\n")


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float | None:
    """Return the list price of some tokens, or None for a model without a price here.

    Parameters
    ----------
    model : str
        Model ID.
    input_tokens, output_tokens : int
        Tokens.

    Returns
    -------
    float or None
        US dollars.
    """
    prices = PRICES_PER_MTOK.get(model)
    if prices is None:
        return None
    return (input_tokens * prices[0] + output_tokens * prices[1]) / TOKENS_PER_MTOK


def expected_decision(folder_name: str) -> Decision | None:
    """Return the decision a subfolder's name asks for.

    Parameters
    ----------
    folder_name : str
        A subfolder's name, which may start with ``approve``, ``review`` or ``reject`` (any case),
        alone or followed by ``_`` and a category.

    Returns
    -------
    Decision or None
        None for a name that doesn't start with a decision.

    Examples
    --------
    >>> expected_decision("review_people_main") is Decision.REVIEW
    True
    >>> expected_decision("holiday_extras") is None
    True
    """
    label = folder_name.partition(LABEL_SEPARATOR)[0]
    try:
        return Decision(label.lower())
    except ValueError:
        return None


def _photo_files(folder: Path) -> list[Path]:
    """Return the JPEG, PNG and WebP files directly in a folder."""
    return [path for path in folder.iterdir() if path.is_file() and path.suffix.lower() in PHOTO_SUFFIXES]


def find_photos(folder: Path, max_photos: int) -> list[SamplePhoto]:
    """Return the photos in a sample folder and its subfolders (one level), by path.

    Parameters
    ----------
    folder : Path
        The sample folder.
    max_photos : int
        Most photos one run may screen.

    Returns
    -------
    list of SamplePhoto
        JPEG, PNG and WebP files, each labeled by its subfolder's name if that starts with a decision.

    Raises
    ------
    RunError
        If the folder doesn't exist, has no photos, or has more than ``max_photos``.
    """
    if not folder.is_dir():
        raise RunError(f"{folder} is not a folder")
    photos = [SamplePhoto(path, path.name, None, None) for path in _photo_files(folder)]
    for subfolder in folder.iterdir():
        if not subfolder.is_dir() or subfolder.name.startswith(HIDDEN_PREFIX):
            continue
        expected = expected_decision(subfolder.name)
        photos += [
            SamplePhoto(path, f"{subfolder.name}/{path.name}", subfolder.name, expected)
            for path in _photo_files(subfolder)
        ]
    if not photos:
        raise RunError(f"no {', '.join(sorted(PHOTO_SUFFIXES))} files in {folder} or its subfolders")
    if len(photos) > max_photos:
        raise RunError(f"{len(photos)} photos is more than --max-photos {max_photos}")
    return sorted(photos, key=lambda photo: photo.name)


def browser_jpeg(path: Path, limits: Limits) -> bytes:
    """Shrink and re-encode a photo as the browser does before uploading it (PLAN §5.5).

    Parameters
    ----------
    path : Path
        A photo Pillow can open.
    limits : Limits
        The shared upload limits (longest edge, largest file).

    Returns
    -------
    bytes
        A JPEG the processor would accept.

    Raises
    ------
    RunError
        If the file can't be opened, or is too big even at the lower quality.
    """
    max_edge = limits.photo_max_edge_px
    saved_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = SAMPLE_MAX_PIXELS
    try:
        with Image.open(path) as opened:
            # Lets a large JPEG decode at a reduced size, which is quicker; other formats ignore it.
            opened.draft("RGB", (max_edge, max_edge))
            image = ImageOps.exif_transpose(opened).convert("RGB")
    except (UnidentifiedImageError, OSError) as exc:
        reason = type(exc).__name__
        raise RunError(f"{path.name} can't be opened ({reason}); convert HEIC to JPEG first") from exc
    finally:
        Image.MAX_IMAGE_PIXELS = saved_limit
    image.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
    for quality in BROWSER_QUALITIES:
        buffer = io.BytesIO()
        image.save(buffer, PILLOW_JPEG_FORMAT, quality=quality)
        if buffer.tell() <= limits.photo_max_bytes:
            return buffer.getvalue()
    raise RunError(f"{path.name} is too big even at JPEG quality {BROWSER_QUALITIES[-1]}")


def screening_jpeg(path: Path, limits: Limits) -> bytes:
    """Return the version of a photo Claude sees in production.

    Parameters
    ----------
    path : Path
        A sample photo.
    limits : Limits
        The shared upload limits.

    Returns
    -------
    bytes
        The processor's screening-size JPEG, without metadata.

    Raises
    ------
    RunError
        If the browser or the processor would refuse it.
    """
    upload = browser_jpeg(path, limits)
    try:
        return process_photo(upload, limits.photo_max_bytes, limits.photo_max_edge_px).screening
    except ImageRejectedError as exc:
        raise RunError(f"{path.name}: the processor would refuse it ({exc})") from exc


def screen_all(
    photos: Sequence[tuple[SamplePhoto, bytes]],
    screeners: Mapping[str, Screener],
    recorder: CallRecorder,
    progress: Callable[[str], None],
) -> list[PhotoResult]:
    """Screen every photo with every model, one call at a time.

    Parameters
    ----------
    photos : Sequence of (SamplePhoto, bytes)
        Sample photos and their screening-size JPEGs.
    screeners : Mapping of str to Screener
        One per model ID, in the order to report them.
    recorder : CallRecorder
        Attached to the screening logger, to read each call's usage.
    progress : Callable[[str], None]
        Receives one line per photo.

    Returns
    -------
    list of PhotoResult
        In the order of ``photos``.
    """
    results = []
    width = max((len(sample.name) for sample, _ in photos), default=0)
    for index, (sample, jpeg) in enumerate(photos, start=1):
        outcomes = []
        for model, screener in screeners.items():
            recorder.take()
            result = screener.screen(jpeg)
            outcomes.append(
                Outcome(model, result.decision, result.basis, result.reasons, result.caption, recorder.take())
            )
        photo = PhotoResult(sample.name, tuple(outcomes), sample.expected, sample.folder)
        decisions = "  ".join(f"{outcome.decision:<7}" for outcome in photo.outcomes)
        mark = "" if photo.agree else "  ≠"
        if any(photo.missed_label(outcome) for outcome in photo.outcomes):
            mark += f"  ✗ expected {photo.expected}"
        progress(f"[{index}/{len(photos)}] {photo.name:<{width}}  {decisions}{mark}")
        results.append(photo)
    return results


def report(results: Sequence[PhotoResult], models: Sequence[str]) -> list[str]:
    """Return the summary: label scores overall and per folder, photos to look at, decisions and usage.

    Parameters
    ----------
    results : Sequence of PhotoResult
        The run's results.
    models : Sequence of str
        Model IDs, the production model first.

    Returns
    -------
    list of str
        Lines to print.
    """
    agreed = sum(1 for result in results if result.agree)
    lines = [f"Agreed on {agreed} of {len(results)} photos."]
    lines += _label_lines(results, models)
    lines += _folder_lines(results, models)
    to_look_at = [result for result in results if result.needs_a_look]
    if to_look_at:
        lines += ["", "Photos to look at (the models disagree, or one missed your label):"]
    for result in to_look_at:
        lines += _photo_lines(result)
    lines += _table_lines(results, models)
    lines += _usage_lines(results, models)
    return lines


def _label_lines(results: Sequence[PhotoResult], models: Sequence[str]) -> list[str]:
    """Return each model's score against the owner's labels; nothing if no photo has a label."""
    labeled = [result for result in results if result.expected is not None]
    if not labeled:
        return []
    lines = ["", f"Against your labels ({len(labeled)} of {len(results)} photos labeled):"]
    for index, model in enumerate(models):
        outcomes = [(result.outcomes[index].decision, result.expected) for result in labeled]
        matched = sum(1 for decision, expected in outcomes if decision is expected)
        # The miss that matters most: a photo published that the owner would have held back.
        approved = sum(
            1
            for decision, expected in outcomes
            if decision is Decision.APPROVE and expected is not Decision.APPROVE
        )
        lines.append(f"  {model}: {matched} of {len(labeled)} match; {approved} approved against your label")
    return lines


def _folder_lines(results: Sequence[PhotoResult], models: Sequence[str]) -> list[str]:
    """Return, for each labeled folder, how many of its photos each model matched."""
    folders = sorted({result.folder for result in results if result.folder and result.expected is not None})
    if not folders:
        return []
    width = max(len(folder) for folder in folders)
    column = max(len(model) for model in models) + COLUMN_GAP
    lines = ["", "By folder (photos matching the folder's label):"]
    lines.append("  " + " " * width + "".join(f"{model:>{column}}" for model in models))
    for folder in folders:
        members = [result for result in results if result.folder == folder]
        scores = []
        for index in range(len(models)):
            matched = sum(1 for result in members if not result.missed_label(result.outcomes[index]))
            scores.append(f"{matched}/{len(members)}")
        lines.append(f"  {folder:<{width}}" + "".join(f"{score:>{column}}" for score in scores))
    return lines


def _photo_lines(result: PhotoResult) -> list[str]:
    """Return one photo's outcomes in full, marking any that miss its label."""
    expected = UNLABELED if result.expected is None else result.expected
    lines = [f"  {result.name} (expected: {expected})"]
    for outcome in result.outcomes:
        reasons = "; ".join(outcome.reasons)
        mark = "  ✗" if result.missed_label(outcome) else ""
        lines.append(f"    {outcome.model}: {outcome.decision} ({outcome.basis}) — {reasons}{mark}")
        if outcome.caption:
            lines.append(f"      caption: {outcome.caption}")
    return lines


def _table_lines(results: Sequence[PhotoResult], models: Sequence[str]) -> list[str]:
    """Return a table of decisions for the first model against each other model."""
    lines: list[str] = []
    decisions = tuple(Decision)
    for other in range(1, len(models)):
        lines += ["", f"Decisions: rows {models[0]}, columns {models[other]}"]
        lines.append(" " * 10 + "".join(f"{decision:>9}" for decision in decisions))
        pairs = [(result.outcomes[0].decision, result.outcomes[other].decision) for result in results]
        for row in decisions:
            counts = [pairs.count((row, column)) for column in decisions]
            lines.append(f"  {row:<8}" + "".join(f"{count:>9}" for count in counts))
    return lines


def _usage_lines(results: Sequence[PhotoResult], models: Sequence[str]) -> list[str]:
    """Return each model's answers, failures, mean latency, tokens and cost."""
    lines = ["", "Per model:"]
    for index, model in enumerate(models):
        outcomes = [result.outcomes[index] for result in results]
        used = [outcome.usage for outcome in outcomes if outcome.usage is not None]
        failed = sum(1 for outcome in outcomes if outcome.basis is not Basis.MODEL)
        input_tokens = sum(usage.input_tokens for usage in used)
        output_tokens = sum(usage.output_tokens for usage in used)
        latency = sum(usage.latency_ms for usage in used) // len(used) if used else 0
        cost = cost_usd(model, input_tokens, output_tokens)
        price = f"${cost:.4f}" if cost is not None else "no price on file"
        lines.append(
            f"  {model}: {len(used)} answers, {failed} without a model answer, mean {latency} ms, "
            f"{input_tokens} in / {output_tokens} out tokens, {price}"
        )
    return lines


def estimate_usd(models: Sequence[str], photo_count: int) -> float | None:
    """Return the run's estimated list price, or None if a model has no price here.

    Parameters
    ----------
    models : Sequence of str
        Model IDs.
    photo_count : int
        Photos to screen.

    Returns
    -------
    float or None
        US dollars.
    """
    costs = [cost_usd(model, ESTIMATE_INPUT_TOKENS, ESTIMATE_OUTPUT_TOKENS) for model in models]
    if any(cost is None for cost in costs):
        return None
    return photo_count * sum(cost for cost in costs if cost is not None)


def _ask(question: str) -> bool:
    """Ask a yes/no question on the terminal."""
    return input(f"{question} [y/N] ").strip().lower() in CONFIRM_ANSWERS


def run(
    args: argparse.Namespace,
    make_screener: Callable[[str], Screener],
    confirm: Callable[[str], bool],
) -> list[PhotoResult]:
    """Prepare the photos, ask before paying, screen them, and print the report.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed arguments.
    make_screener : Callable[[str], Screener]
        Builds the screener for a model ID.
    confirm : Callable[[str], bool]
        Asks the owner a yes/no question (skipped with ``--yes``).

    Returns
    -------
    list of PhotoResult
        The results, also written to ``--out`` if given.

    Raises
    ------
    RunError
        If the photos can't be used or the owner says no.
    """
    models: list[str] = args.models
    if args.out is not None and not args.out.parent.is_dir():
        raise RunError(f"--out: {args.out.parent} is not a folder")
    limits = load_shared_settings().limits
    samples = find_photos(args.folder, args.max_photos)
    photos = [(sample, screening_jpeg(sample.path, limits)) for sample in samples]
    estimate = estimate_usd(models, len(photos))
    price = "cost unknown (no price here)"
    if estimate is not None:
        price = f"about ${estimate:.2f} at list prices"
    calls = len(photos) * len(models)
    question = f"Screen {len(photos)} photos with {', '.join(models)}: {calls} calls, {price}?"
    if not args.yes and not confirm(question):
        raise RunError("cancelled; nothing was sent")
    recorder = CallRecorder()
    screening_logger = logging.getLogger(SCREENING_LOGGER)
    saved_level = screening_logger.level
    screening_logger.setLevel(logging.INFO)
    screening_logger.addHandler(recorder)
    try:
        results = screen_all(photos, {model: make_screener(model) for model in models}, recorder, _out)
    finally:
        screening_logger.removeHandler(recorder)
        screening_logger.setLevel(saved_level)
    _out()
    for line in report(results, models):
        _out(line)
    if args.out is not None:
        args.out.write_text(json.dumps([asdict(result) for result in results], indent=2), encoding="utf-8")
        _out(f"\nResults written to {args.out}")
    return results


def _models(value: str) -> list[str]:
    """Parse a comma-separated list of model IDs."""
    models = [model.strip() for model in value.split(",") if model.strip()]
    if len(models) < 2:
        raise argparse.ArgumentTypeError("give at least two models, the production one first")
    return models


def build_parser() -> argparse.ArgumentParser:
    """Return the argument parser.

    Returns
    -------
    argparse.ArgumentParser
        The parser.
    """
    parser = argparse.ArgumentParser(
        prog="scripts/compare-models", description="Screen sample photos with each model, side by side."
    )
    parser.add_argument("folder", type=Path, help="folder of JPEG, PNG or WebP sample photos")
    parser.add_argument(
        "--models",
        type=_models,
        default=list(DEFAULT_MODELS),
        help=f"comma-separated model IDs, production first (default: {','.join(DEFAULT_MODELS)})",
    )
    parser.add_argument("--max-photos", type=int, default=DEFAULT_MAX_PHOTOS, help="refuse larger folders")
    parser.add_argument("--out", type=Path, help="also write every result as JSON to this file")
    parser.add_argument("--yes", action="store_true", help="don't ask before the paid calls")
    return parser


@functools.cache
def _signed_in_client() -> anthropic.Anthropic:
    """Return a client on the Console sign-in, checked with a free request (built once, when first needed)."""
    try:
        client = anthropic.Anthropic(timeout=REQUEST_TIMEOUT_SECONDS, max_retries=MAX_RETRIES)
        client.models.list(limit=1)
    # TypeError: the SDK's "Could not resolve authentication method" when no credential is found.
    except (anthropic.AnthropicError, TypeError) as exc:
        raise RunError(
            f"Claude credentials not accepted ({type(exc).__name__}); sign in with `ant auth login`"
        ) from exc
    return client


def main(argv: Sequence[str] | None = None) -> int:
    """Run the comparison.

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
        # The client is made only after the owner says yes, so a bad folder never reaches the API.
        run(args, lambda model: ClaudeScreener(_signed_in_client(), model), _ask)
    except RunError as exc:
        logger.error("%s", exc)  # noqa: TRY400 -- an expected error; no traceback wanted
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
