"""Entry point of the ``geocode-refresh`` Lambda (EventBridge Scheduler, daily)."""

from __future__ import annotations

import os
from typing import Protocol

from holiday_lights.context import build_refresh_context
from holiday_lights.obs import MS_PER_SECOND, configure_logging
from holiday_lights.refresh import handle_refresh

DEFAULT_LOG_LEVEL = "INFO"

configure_logging(os.environ.get("LOG_LEVEL", DEFAULT_LOG_LEVEL))
# Built once per container: configuration, AWS clients and the HTTP pool are reused across runs.
_CONTEXT = build_refresh_context()


class LambdaContext(Protocol):
    """The part of the Lambda context object the job uses."""

    def get_remaining_time_in_millis(self) -> int:
        """Return milliseconds before the invocation times out."""
        ...


def handler(event: dict[str, object], context: LambdaContext) -> dict[str, int]:  # noqa: ARG001 -- Lambda signature
    """Run one refresh.

    Parameters
    ----------
    event : dict of str to object
        Scheduler event (unused).
    context : LambdaContext
        Lambda context; gives the time left.

    Returns
    -------
    dict of str to int
        The run's counts.

    Raises
    ------
    holiday_lights.refresh.RefreshFailedError
        If the run left coordinates unrefreshed (PLAN §7.3); Lambda counts it as an error, which alarms.
    Exception
        Anything else that stops the run (AWS errors, a malformed item), after it is logged.
    """
    return handle_refresh(_CONTEXT, lambda: context.get_remaining_time_in_millis() / MS_PER_SECOND)
