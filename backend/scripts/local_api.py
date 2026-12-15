"""Run the API on this machine against the dev stage, to step through it in a debugger (docs/DEBUG.md).

Each request goes to ``router.handle_api_event``, the function the ``api`` Lambda's entry point calls, so a
breakpoint anywhere in the API code works. The table, bucket, topic, secrets and Google lookups are dev's
real ones, so a write shows up on dev.

Settings and the AWS profile come from environment variables, which the PyCharm configuration loads from
``~/.pyconfig/holiday-lights-dev.env``. From ``backend/``, with those variables set::

    .venv/bin/python -m scripts.local_api

This server stands in for CloudFront and API Gateway: it matches the route and adds the two headers
CloudFront adds. It has no cache, throttle or timeout, and it handles one request at a time, so nothing else
runs while you are stopped at a breakpoint.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from collections.abc import Mapping
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qsl, unquote, urlsplit

from botocore.exceptions import BotoCoreError, ClientError

from holiday_lights.config import ConfigError
from holiday_lights.context import AppContext, build_api_context
from holiday_lights.obs import configure_logging
from holiday_lights.router import ROUTES, handle_api_event
from holiday_lights.web import ORIGIN_VERIFY_HEADER, VIEWER_ADDRESS_HEADER

logger = logging.getLogger("local_api")

# Loopback only: the server adds the origin secret to every request, so nothing else may reach it.
HOST = "127.0.0.1"
PORT = 8001
# The owner's AWS profile can also write to prod, so any other stage is refused.
ALLOWED_STAGE = "dev"
DEFAULT_LOG_LEVEL = "INFO"
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"
LOGIN_HINT = "sign in with: aws sso login --profile living"
# What API Gateway answers when no route matches; the Lambda is never called.
NO_ROUTE_BODY = json.dumps({"message": "Not Found"}).encode("utf-8")
_PATH_PARAMETER = re.compile(r"\{(\w+)\}")


def _route_pattern(path: str) -> re.Pattern[str]:
    """Turn a route's path, such as ``/api/displays/{placeId}``, into a pattern with named groups."""
    return re.compile(_PATH_PARAMETER.sub(r"(?P<\1>[^/]+)", path))


_ROUTE_PATTERNS = {key: _route_pattern(key.split(" ", 1)[1]) for key in ROUTES}


def build_event(
    method: str, target: str, headers: Mapping[str, str], body: bytes, origin_verify: str, client: str
) -> dict[str, object] | None:
    """Build the API Gateway event (payload format 2.0) for one request, as CloudFront would forward it.

    Parameters
    ----------
    method : str
        HTTP method.
    target : str
        Request target: the path and any query string.
    headers : Mapping of str to str
        Request headers.
    body : bytes
        Request body; empty for none.
    origin_verify : str
        The value CloudFront adds as ``X-Origin-Verify``.
    client : str
        The caller's ``address:port``, sent as ``CloudFront-Viewer-Address``.

    Returns
    -------
    dict of str to object, or None
        The event, or None if no route matches.
    """
    url = urlsplit(target)
    for route_key, pattern in _ROUTE_PATTERNS.items():
        match = pattern.fullmatch(url.path)
        if match is None or not route_key.startswith(f"{method} "):
            continue
        event_headers = {name.lower(): value for name, value in headers.items()}
        # Set last, so a caller can't supply its own, as behind CloudFront.
        event_headers[ORIGIN_VERIFY_HEADER] = origin_verify
        event_headers[VIEWER_ADDRESS_HEADER] = client
        return {
            "version": "2.0",
            "routeKey": route_key,
            "headers": event_headers,
            "pathParameters": {name: unquote(value) for name, value in match.groupdict().items()},
            "queryStringParameters": dict(parse_qsl(url.query)),
            "body": body.decode("utf-8", errors="replace") if body else None,
            "isBase64Encoded": False,
        }
    return None


def handler_class(ctx: AppContext, origin_verify: str) -> type[BaseHTTPRequestHandler]:
    """Return the HTTP handler that passes each request to the API's router.

    Parameters
    ----------
    ctx : AppContext
        The API's context.
    origin_verify : str
        The value CloudFront adds as ``X-Origin-Verify``.

    Returns
    -------
    type of BaseHTTPRequestHandler
        A handler class for ``HTTPServer``.
    """

    class LocalApiHandler(BaseHTTPRequestHandler):
        """Answers GET and POST through ``handle_api_event``, which logs each request's entry and exit."""

        def do_GET(self) -> None:
            """Answer a GET request."""
            self._answer()

        def do_POST(self) -> None:
            """Answer a POST request."""
            self._answer()

        def log_message(self, format: str, *args: object) -> None:
            """Skip the built-in access line; the router already logs every request."""

        def _answer(self) -> None:
            """Run one request through the router and write its response."""
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            client = f"{self.client_address[0]}:{self.client_address[1]}"
            event = build_event(
                self.command, self.path, dict(self.headers.items()), body, origin_verify, client
            )
            if event is None:
                logger.warning("request.no_route method=%s path=%s", self.command, urlsplit(self.path).path)
                self._write(HTTPStatus.NOT_FOUND, {"content-type": "application/json"}, NO_ROUTE_BODY)
                return
            response = handle_api_event(ctx, event)
            headers = response["headers"]
            self._write(
                int(str(response["statusCode"])),
                headers if isinstance(headers, dict) else {},
                str(response["body"]).encode("utf-8"),
            )

        def _write(self, status: int, headers: Mapping[str, str], body: bytes) -> None:
            """Send a status, headers and a body."""
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return LocalApiHandler


def main() -> int:
    """Serve the API until interrupted.

    Returns
    -------
    int
        Exit status: 0 when stopped, 1 if the settings or the AWS sign-in are not usable.
    """
    configure_logging(os.environ.get("LOG_LEVEL", DEFAULT_LOG_LEVEL))
    logging.basicConfig(format=LOG_FORMAT)
    stage = os.environ.get("STAGE")
    if stage != ALLOWED_STAGE:
        logger.error("STAGE must be %s, not %s; is the env file loaded?", ALLOWED_STAGE, stage)
        return 1
    try:
        ctx = build_api_context()
        # Read now, so an expired sign-in is reported here and not on the first request.
        origin_verify = ctx.origin_verify_value()
    except ConfigError as exc:
        logger.error("Settings: %s", exc)  # noqa: TRY400 -- an expected error; no traceback wanted
        return 1
    except (BotoCoreError, ClientError) as exc:
        logger.error("AWS: %s; %s", exc, LOGIN_HINT)  # noqa: TRY400 -- an expected error; no traceback wanted
        return 1
    with HTTPServer((HOST, PORT), handler_class(ctx, origin_verify)) as server:
        logger.info("Serving the %s API on http://%s:%d (writes go to %s)", stage, HOST, PORT, stage)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            logger.info("Stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
