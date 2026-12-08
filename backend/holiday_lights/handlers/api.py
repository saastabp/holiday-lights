"""Entry point of the ``api`` Lambda (API Gateway HTTP API, payload format 2.0)."""

from __future__ import annotations

import os

from holiday_lights.context import build_api_context
from holiday_lights.obs import configure_logging
from holiday_lights.router import handle_api_event

DEFAULT_LOG_LEVEL = "INFO"

configure_logging(os.environ.get("LOG_LEVEL", DEFAULT_LOG_LEVEL))
# Built once per container: configuration, AWS clients and the HTTP pool are reused across requests.
_CONTEXT = build_api_context()


def handler(event: dict[str, object], context: object) -> dict[str, object]:  # noqa: ARG001 -- Lambda signature
    """Handle one API request.

    Parameters
    ----------
    event : dict of str to object
        HTTP API event.
    context : object
        Lambda context (unused).

    Returns
    -------
    dict of str to object
        The proxy response.
    """
    return handle_api_event(_CONTEXT, event)
