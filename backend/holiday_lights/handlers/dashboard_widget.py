"""Entry point of the ``dashboard-widget`` Lambda: the dashboard's "Recent new displays" custom widget."""

from __future__ import annotations

import os

from holiday_lights.context import build_dashboard_context
from holiday_lights.dashboard import handle_widget
from holiday_lights.obs import configure_logging

DEFAULT_LOG_LEVEL = "INFO"

configure_logging(os.environ.get("LOG_LEVEL", DEFAULT_LOG_LEVEL))
# Built once per container: configuration and AWS clients are reused across requests.
_CONTEXT = build_dashboard_context()


def handler(event: dict[str, object], context: object) -> str:  # noqa: ARG001 -- Lambda signature
    """Return the widget's HTML for one CloudWatch request.

    Parameters
    ----------
    event : dict of str to object
        The custom-widget request (``widgetContext``, or ``describe``).
    context : object
        Lambda context (unused).

    Returns
    -------
    str
        HTML for the widget, or its description.

    Raises
    ------
    Exception
        Whatever stopped the widget from rendering, after it is logged; CloudWatch shows it in the widget.
    """
    return handle_widget(_CONTEXT, event)
