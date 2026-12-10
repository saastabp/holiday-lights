"""What the owner's paid screening runs share: list prices, the usage a screener logs, the yes before paying.

``scripts/compare_models.py`` (photos, PLAN §7.2) and ``scripts/screen_note_samples.py`` (notes, §7.5) run
the production screeners on the owner's machine with their Claude Console sign-in (``ant auth login``),
which creates no API key; the deployed Lambdas keep using Workload Identity Federation only.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass

import anthropic

# List prices in US dollars per million tokens (input, output) for prompts of 100K tokens or fewer, as of
# 2026-12. Check the Claude pricing page before relying on them; an unknown model shows no cost.
PRICES_PER_MTOK: Mapping[str, tuple[float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-opus-5-5": (4.00, 20.00),
}
TOKENS_PER_MTOK = 1_000_000
CONFIRM_ANSWERS = ("y", "yes")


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


class CallRecorder(logging.Handler):
    """Keeps the latency and tokens a screener logs for each call that returns.

    Parameters
    ----------
    call_log : re.Pattern of str
        Matches the screener's call line, with the latency, input and output tokens as its three groups.
    """

    def __init__(self, call_log: re.Pattern[str]) -> None:
        super().__init__(logging.INFO)
        self._call_log = call_log
        self._latest: Usage | None = None

    def emit(self, record: logging.LogRecord) -> None:
        """Keep the usage from a call line.

        Parameters
        ----------
        record : logging.LogRecord
            Any record from the screener's logger.
        """
        match = self._call_log.search(record.getMessage())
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


@contextmanager
def recording(logger_name: str, call_log: re.Pattern[str]) -> Iterator[CallRecorder]:
    """Record a screener's call lines while the block runs, then restore its logger.

    Parameters
    ----------
    logger_name : str
        The screener's logger, such as ``holiday_lights.screening``.
    call_log : re.Pattern of str
        Matches its call line (see ``CallRecorder``).

    Yields
    ------
    CallRecorder
        Attached to the logger, at INFO.
    """
    recorder = CallRecorder(call_log)
    screener_logger = logging.getLogger(logger_name)
    saved_level = screener_logger.level
    screener_logger.setLevel(logging.INFO)
    screener_logger.addHandler(recorder)
    try:
        yield recorder
    finally:
        screener_logger.removeHandler(recorder)
        screener_logger.setLevel(saved_level)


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

    Examples
    --------
    >>> cost_usd("claude-haiku-5-5", 1_000_000, 0)
    0.1
    """
    prices = PRICES_PER_MTOK.get(model)
    if prices is None:
        return None
    return (input_tokens * prices[0] + output_tokens * prices[1]) / TOKENS_PER_MTOK


def ask(question: str) -> bool:
    """Ask the owner a yes/no question on the terminal.

    Parameters
    ----------
    question : str
        The question, without the ``[y/N]``.

    Returns
    -------
    bool
        True only for an explicit yes.
    """
    return input(f"{question} [y/N] ").strip().lower() in CONFIRM_ANSWERS


def signed_in_client(*, timeout_seconds: float, max_retries: int) -> anthropic.Anthropic:
    """Return a client on the owner's Console sign-in, checked with a free request.

    Parameters
    ----------
    timeout_seconds : float
        Per-attempt timeout.
    max_retries : int
        Retries after a failed attempt.

    Returns
    -------
    anthropic.Anthropic
        The client.

    Raises
    ------
    RunError
        If no credential is found or it is refused.
    """
    try:
        client = anthropic.Anthropic(timeout=timeout_seconds, max_retries=max_retries)
        client.models.list(limit=1)
    # TypeError: the SDK's "Could not resolve authentication method" when no credential is found.
    except (anthropic.AnthropicError, TypeError) as exc:
        raise RunError(
            f"Claude credentials not accepted ({type(exc).__name__}); sign in with `ant auth login`"
        ) from exc
    return client
