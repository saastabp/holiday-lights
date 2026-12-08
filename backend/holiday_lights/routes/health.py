"""``GET /api/health``: a smoke check that also proves the origin header works."""

from __future__ import annotations

from http import HTTPStatus

from holiday_lights.context import AppContext
from holiday_lights.web import Request, Response


def health(ctx: AppContext, request: Request) -> Response:  # noqa: ARG001 -- every route has this signature
    """Return the stage and deployed version.

    Parameters
    ----------
    ctx : AppContext
        App context.
    request : Request
        The request (unused).

    Returns
    -------
    Response
        200 ``{ok, version, stage}``.
    """
    return Response(HTTPStatus.OK, {"ok": True, "version": ctx.config.app_version, "stage": ctx.config.stage})
