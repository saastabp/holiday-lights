"""Per-client hourly rate limits, keyed on a salted hash of the client IP (raw IPs are never stored)."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
from collections.abc import Callable, Mapping
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from holiday_lights.errors import ApiError, ErrorCode

logger = logging.getLogger(__name__)

WINDOW_SECONDS = 3600
# Counters outlive their window a little so a late request still finds them; TTL removes them after.
COUNTER_TTL_SECONDS = 2 * WINDOW_SECONDS
CLIENT_HASH_HEX_CHARS = 32
RATE_PREFIX = "RATE#"
# An IPv6 subscriber is normally given a whole /64 and can pick any address in it, so the limits count
# the /64; counting single addresses would let one visitor reset their limit at will.
IPV6_CLIENT_PREFIX = 64


class RateAction(StrEnum):
    """Actions with their own hourly limit (values match the ``RATE_LIMITS`` keys)."""

    GEOCODE = "geocode"
    DISPLAYS = "displays"
    NOTES = "notes"
    REPORTS = "reports"


class CounterStore(Protocol):
    """Atomic counters; ``store.Store`` implements it."""

    def increment_counter(self, pk: str, sk: str, expires_at: int) -> int:
        """Add one to a counter and return the new count."""
        ...


def client_key(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str:
    """Return the part of a client address the limits count: the IPv4 address, or the IPv6 /64.

    Parameters
    ----------
    ip : IPv4Address or IPv6Address
        Client IP address.

    Returns
    -------
    str
        The IPv4 address (IPv4-mapped IPv6 addresses included), or the IPv6 network in CIDR form.

    Examples
    --------
    >>> client_key(ipaddress.ip_address("2001:db8:1:2:aaaa::1"))
    '2001:db8:1:2::/64'
    >>> client_key(ipaddress.ip_address("::ffff:203.0.113.7"))
    '203.0.113.7'
    """
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return ip.ipv4_mapped.compressed
        return ipaddress.IPv6Network((ip, IPV6_CLIENT_PREFIX), strict=False).with_prefixlen
    return ip.compressed


def client_hash(salt: str, ip: str) -> str:
    """Return a keyed hash of a client IP, so rate limits never store the IP itself.

    Parameters
    ----------
    salt : str
        Secret salt (rotated each season).
    ip : str
        Client key from ``client_key``.

    Returns
    -------
    str
        Hex digest prefix of ``HMAC-SHA256(salt, ip)``.
    """
    digest = hmac.new(salt.encode("utf-8"), ip.encode("utf-8"), hashlib.sha256).hexdigest()
    return digest[:CLIENT_HASH_HEX_CHARS]


class RateLimiter:
    """Fixed one-hour windows per client and action.

    Parameters
    ----------
    counters : CounterStore
        Where counts are kept.
    limits : Mapping of RateAction to int
        Requests allowed per client per window.
    clock : Callable[[], datetime]
        Current time (UTC); injectable for tests.
    """

    def __init__(
        self, counters: CounterStore, limits: Mapping[RateAction, int], clock: Callable[[], datetime]
    ) -> None:
        self._counters = counters
        self._limits = limits
        self._clock = clock

    def check(self, client: str, action: RateAction) -> None:
        """Count one request and refuse it if the client is over its limit.

        Parameters
        ----------
        client : str
            Client hash.
        action : RateAction
            The action being attempted.

        Raises
        ------
        ApiError
            ``rate_limited`` with ``retry_after`` set to the seconds left in the window.
        """
        now = int(self._clock().timestamp())
        window_start = now - now % WINDOW_SECONDS
        count = self._counters.increment_counter(
            f"{RATE_PREFIX}{client}", f"{action}#{window_start}", window_start + COUNTER_TTL_SECONDS
        )
        limit = self._limits[action]
        if count > limit:
            logger.warning(
                "authz.rate_limit decision=denied action=%s client=%s count=%d limit=%d",
                action,
                client,
                count,
                limit,
            )
            raise ApiError(
                ErrorCode.RATE_LIMITED,
                "Too many requests. Please try again later.",
                retry_after=window_start + WINDOW_SECONDS - now,
            )
        logger.info(
            "authz.rate_limit decision=allowed action=%s client=%s count=%d limit=%d",
            action,
            client,
            count,
            limit,
        )
