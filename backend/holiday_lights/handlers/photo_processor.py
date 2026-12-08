"""Entry point of the ``photo-processor`` Lambda (S3 ``ObjectCreated`` on ``uploads/``, asynchronous)."""

from __future__ import annotations

import os

from holiday_lights.context import build_processor_context
from holiday_lights.obs import configure_logging
from holiday_lights.processor import handle_event

DEFAULT_LOG_LEVEL = "INFO"

configure_logging(os.environ.get("LOG_LEVEL", DEFAULT_LOG_LEVEL))
# Built once per container: configuration, AWS clients and the Claude client are reused across events.
_CONTEXT = build_processor_context()


def handler(event: dict[str, object], context: object) -> dict[str, int]:  # noqa: ARG001 -- Lambda signature
    """Process the uploads in one S3 event.

    Parameters
    ----------
    event : dict of str to object
        S3 notification event.
    context : object
        Lambda context (unused).

    Returns
    -------
    dict of str to int
        How many records ended in each outcome.

    Raises
    ------
    Exception
        Whatever stopped a photo from reaching even review, after it is logged; Lambda retries the event
        twice, and the processor-errors alarm reports it.
    """
    return handle_event(_CONTEXT, event)
