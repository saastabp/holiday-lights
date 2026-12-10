"""What a screening can decide and on what basis, shared by photo and note screening (PLAN §7.2, §7.5).

It imports nothing from the Anthropic SDK, so the ``api`` Lambda can use it at cold start and load the SDK
only when it screens its first note.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterable
from enum import StrEnum

from holiday_lights.validation import normalize_text

# Reasons are for the owner only; keep a few short ones.
MAX_REASONS = 3
REASON_MAX_CHARS = 200


class Decision(StrEnum):
    """What happens to a photo or a note."""

    APPROVE = "approve"
    REJECT = "reject"
    REVIEW = "review"


class Basis(StrEnum):
    """Where a decision came from; it decides the owner notice and the error metric."""

    # Claude answered.
    MODEL = "model"
    # Claude declined to answer (stop reason "refusal"): something the owner should look at.
    REFUSED = "refused"
    # Photos in manual mode: every one goes to the owner without a call.
    MANUAL = "manual"
    # Notes with screening off: published without a call, as before M5.
    OFF = "off"
    DAILY_CAP = "daily_cap"
    # No usable answer: timeout, API or credential error, max_tokens stop, or output that failed the checks.
    FAILED = "failed"


def clean_reasons(reasons: Iterable[str]) -> tuple[str, ...]:
    """Return Claude's reasons as the owner sees them: normalised, cut short, without blanks, at most three.

    Parameters
    ----------
    reasons : Iterable of str
        Reasons from a checked answer.

    Returns
    -------
    tuple of str
        At most ``MAX_REASONS``, each at most ``REASON_MAX_CHARS`` characters.

    Examples
    --------
    >>> clean_reasons(["  a lit   house ", "", "x", "y", "z"])
    ('a lit house', 'x', 'y')
    """
    cleaned = (normalize_text(reason)[:REASON_MAX_CHARS] for reason in reasons)
    return tuple(reason for reason in cleaned if reason)[:MAX_REASONS]


def answer_fields(text: str, fields: Collection[str]) -> dict[str, object] | None:
    """Return Claude's answer as a JSON object with exactly the given fields, or None if it is anything else.

    Parameters
    ----------
    text : str
        The answer text.
    fields : Collection of str
        Every field the schema requires; no others are allowed.

    Returns
    -------
    dict of str to object or None
        The object, its values still to be checked.

    Examples
    --------
    >>> answer_fields('{"decision": "approve"}', ["decision"])
    {'decision': 'approve'}
    >>> answer_fields('{"decision": "approve", "extra": 1}', ["decision"]) is None
    True
    """
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or set(data) != set(fields):
        return None
    return data


def string_list(value: object) -> list[str] | None:
    """Return a value as a list of strings, or None if it is anything else.

    Parameters
    ----------
    value : object
        A value from a parsed answer.

    Returns
    -------
    list of str or None
        The list.

    Examples
    --------
    >>> string_list(["a", "b"])
    ['a', 'b']
    >>> string_list(["a", 1]) is None
    True
    """
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        return None
    return value
