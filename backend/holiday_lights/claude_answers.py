"""Reading Claude's structured answer from a Messages API reply, for photo and note screening (§7.2, §7.5).

Every reply that isn't a complete answer becomes a reason to hold the item for the owner: a refusal, or a
stop for any reason but the end of the answer. This module imports the Anthropic SDK; note screening loads
it only when it screens its first note.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import anthropic
from anthropic.types import Message, TextBlock
from botocore.exceptions import BotoCoreError, ClientError

from holiday_lights.screening_outcomes import Basis

logger = logging.getLogger(__name__)

STOP_END_TURN = "end_turn"
STOP_REFUSAL = "refusal"
# What a failed call raises: the SDK's errors (timeouts, API and credential errors), and botocore's when STS
# can't issue the identity token the SDK exchanges.
CALL_ERRORS = (anthropic.AnthropicError, BotoCoreError, ClientError)


@dataclass(frozen=True)
class Reply:
    """A reply's answer text, or why there is none.

    Parameters
    ----------
    basis : Basis
        ``MODEL`` when ``text`` holds the answer; ``REFUSED`` or ``FAILED`` when it doesn't.
    text : str or None
        The answer's JSON text, still to be checked.
    reason : str or None
        For the owner, when there is no answer.
    """

    basis: Basis
    text: str | None
    reason: str | None


def read_reply(response: Message, log_prefix: str, model: str) -> Reply:
    """Return the answer text of a reply, or the reason there is none.

    The text itself is never logged: it may repeat what was screened.

    Parameters
    ----------
    response : Message
        The Messages API reply.
    log_prefix : str
        Start of the event names logged, such as ``screening`` or ``note_screening``.
    model : str
        The model asked, for the log.

    Returns
    -------
    Reply
        The text on the ``MODEL`` basis, or a reason on the ``REFUSED`` or ``FAILED`` basis.
    """
    if response.stop_reason == STOP_REFUSAL:
        category = response.stop_details.category if response.stop_details else None
        logger.warning("%s.refusal model=%s category=%s", log_prefix, model, category)
        return Reply(Basis.REFUSED, None, f"Claude declined to screen it ({category})")
    if response.stop_reason != STOP_END_TURN:
        logger.warning("%s.incomplete model=%s stop_reason=%s", log_prefix, model, response.stop_reason)
        return Reply(Basis.FAILED, None, f"incomplete answer ({response.stop_reason})")
    text = next((block.text for block in response.content if isinstance(block, TextBlock)), None)
    if text is None:
        logger.warning("%s.no_text model=%s", log_prefix, model)
        return Reply(Basis.FAILED, None, "answer failed the checks")
    return Reply(Basis.MODEL, text, None)
