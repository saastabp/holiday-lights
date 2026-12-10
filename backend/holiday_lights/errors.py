"""API error types and their HTTP status codes."""

from __future__ import annotations

from enum import StrEnum
from http import HTTPStatus


class ErrorCode(StrEnum):
    """Error codes returned in ``{"error": {"code", "message"}}`` bodies."""

    VALIDATION_FAILED = "validation_failed"
    FORBIDDEN = "forbidden"
    NOT_FOUND = "not_found"
    LIMIT_REACHED = "limit_reached"
    OUTSIDE_AREA = "outside_area"
    NO_MATCH = "no_match"
    # Note screening refused the note; nothing was saved (PLAN §7.5).
    NOTE_REJECTED = "note_rejected"
    RATE_LIMITED = "rate_limited"
    INTERNAL = "internal"
    UPSTREAM_UNAVAILABLE = "upstream_unavailable"


_STATUS_BY_CODE: dict[ErrorCode, HTTPStatus] = {
    ErrorCode.VALIDATION_FAILED: HTTPStatus.BAD_REQUEST,
    ErrorCode.FORBIDDEN: HTTPStatus.FORBIDDEN,
    ErrorCode.NOT_FOUND: HTTPStatus.NOT_FOUND,
    ErrorCode.LIMIT_REACHED: HTTPStatus.CONFLICT,
    ErrorCode.OUTSIDE_AREA: HTTPStatus.UNPROCESSABLE_ENTITY,
    ErrorCode.NO_MATCH: HTTPStatus.UNPROCESSABLE_ENTITY,
    ErrorCode.NOTE_REJECTED: HTTPStatus.UNPROCESSABLE_ENTITY,
    ErrorCode.RATE_LIMITED: HTTPStatus.TOO_MANY_REQUESTS,
    ErrorCode.INTERNAL: HTTPStatus.INTERNAL_SERVER_ERROR,
    ErrorCode.UPSTREAM_UNAVAILABLE: HTTPStatus.SERVICE_UNAVAILABLE,
}


class ApiError(Exception):
    """An error with a code and a message that are safe to show to the visitor.

    Parameters
    ----------
    code : ErrorCode
        The error code; it decides the HTTP status.
    message : str
        A short message for the visitor. Never include secrets or internal details.
    retry_after : int or None, optional
        Seconds until a retry may succeed; sent as ``Retry-After``.
    """

    def __init__(self, code: ErrorCode, message: str, *, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry_after = retry_after

    @property
    def status(self) -> int:
        """Return the HTTP status code for this error.

        Returns
        -------
        int
            The status code.
        """
        return int(_STATUS_BY_CODE[self.code])
