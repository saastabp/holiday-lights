"""Google Geocoding API client. The API key is never logged."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from http import HTTPStatus
from typing import Protocol

import urllib3

from holiday_lights.config import RegionSettings
from holiday_lights.obs import elapsed_ms

logger = logging.getLogger(__name__)

GEOCODE_URL = "https://maps.googleapis.com/maps/api/geocode/json"
LANGUAGE = "en"
# Per attempt; with one retry the worst case stays well inside the 10 s Lambda timeout.
TIMEOUT_SECONDS = 3.0
RETRIES = 1
RETRY_STATUSES = (
    HTTPStatus.INTERNAL_SERVER_ERROR,
    HTTPStatus.BAD_GATEWAY,
    HTTPStatus.SERVICE_UNAVAILABLE,
    HTTPStatus.GATEWAY_TIMEOUT,
)
# Reverse geocoding: only results a person would call an address.
REVERSE_RESULT_TYPES = "street_address|premise|subpremise|route"


class GoogleStatus(StrEnum):
    """Geocoding API ``status`` values this client acts on."""

    OK = "OK"
    ZERO_RESULTS = "ZERO_RESULTS"
    NOT_FOUND = "NOT_FOUND"
    INVALID_REQUEST = "INVALID_REQUEST"


# A lookup that cannot match: treated as "no results", not as an outage.
_NO_MATCH_STATUSES = frozenset(
    {GoogleStatus.ZERO_RESULTS, GoogleStatus.NOT_FOUND, GoogleStatus.INVALID_REQUEST}
)


class GeocodeUnavailableError(Exception):
    """Google could not answer: network failure, quota, denied key or a malformed response."""


class PlaceRetiredError(Exception):
    """Google answered ``NOT_FOUND`` for a place ID: the ID is obsolete (Google's place ID guide)."""


class PlaceLookupError(Exception):
    """Google answered a stored place ID with neither a result nor ``NOT_FOUND``; nothing can be concluded."""


@dataclass(frozen=True)
class GeocodeResult:
    """One geocoding result. Only ``place_id`` may be stored long-term (Google terms, PLAN §8.3).

    Parameters
    ----------
    place_id : str
        Google place ID.
    address : str
        Formatted address; shown to the visitor, never stored.
    lat, lng : float
        Location in decimal degrees.
    partial_match : bool
        Google matched only part of the request.
    """

    place_id: str
    address: str
    lat: float
    lng: float
    partial_match: bool


class Geocoder(Protocol):
    """The lookups the API needs; the Google client and test fakes implement it."""

    def by_place_id(self, place_id: str) -> list[GeocodeResult]:
        """Look up a place ID."""
        ...

    def by_address(self, address: str) -> list[GeocodeResult]:
        """Look up typed address text, biased to the region."""
        ...

    def by_location(self, lat: float, lng: float) -> list[GeocodeResult]:
        """Find addresses nearest a location."""
        ...


class PlaceRefresher(Protocol):
    """The lookup the refresh job needs; the Google client and test fakes implement it."""

    def refresh_place(self, place_id: str) -> GeocodeResult:
        """Look up a stored place ID, telling a retired ID apart from every other answer."""
        ...


def _parse_result(raw: object) -> GeocodeResult | None:
    """Return a result from one raw Google result, or None if it is malformed."""
    if not isinstance(raw, dict):
        return None
    place_id = raw.get("place_id")
    address = raw.get("formatted_address")
    geometry = raw.get("geometry")
    location = geometry.get("location") if isinstance(geometry, dict) else None
    if not isinstance(place_id, str) or not isinstance(address, str) or not isinstance(location, dict):
        return None
    lat = location.get("lat")
    lng = location.get("lng")
    if isinstance(lat, bool) or isinstance(lng, bool):
        return None
    if not isinstance(lat, int | float) or not isinstance(lng, int | float):
        return None
    return GeocodeResult(
        place_id=place_id,
        address=address,
        lat=float(lat),
        lng=float(lng),
        partial_match=raw.get("partial_match") is True,
    )


class GoogleGeocoder:
    """Geocoding API client with a per-attempt timeout and one retry on 5xx or timeout.

    Parameters
    ----------
    http : urllib3.PoolManager
        Shared connection pool, created once at module load.
    api_key : Callable[[], str]
        Returns the current server key (read from the secret cache on each call).
    region : RegionSettings
        Region used to bias and filter lookups.
    """

    def __init__(self, http: urllib3.PoolManager, api_key: Callable[[], str], region: RegionSettings) -> None:
        self._http = http
        self._api_key = api_key
        self._region = region

    def by_place_id(self, place_id: str) -> list[GeocodeResult]:
        """Look up a place ID.

        Parameters
        ----------
        place_id : str
            Google place ID.

        Returns
        -------
        list of GeocodeResult
            Usually one result; empty if the ID is unknown or retired.

        Raises
        ------
        GeocodeUnavailableError
            If Google cannot answer.
        """
        return self._lookup("place_id", {"place_id": place_id})

    def by_address(self, address: str) -> list[GeocodeResult]:
        """Look up typed address text, limited to the region's state and biased to its box.

        Parameters
        ----------
        address : str
            Normalised address text.

        Returns
        -------
        list of GeocodeResult
            Matches, best first; may be empty.

        Raises
        ------
        GeocodeUnavailableError
            If Google cannot answer.
        """
        bounds = self._region.bounds
        return self._lookup(
            "address",
            {
                "address": address,
                "components": self._region.geocode_components,
                "bounds": f"{bounds.south},{bounds.west}|{bounds.north},{bounds.east}",
                "region": self._region.region_code,
            },
        )

    def by_location(self, lat: float, lng: float) -> list[GeocodeResult]:
        """Find the addresses nearest a location (reverse geocoding).

        Parameters
        ----------
        lat, lng : float
            Location in decimal degrees.

        Returns
        -------
        list of GeocodeResult
            Nearest addresses first; may be empty.

        Raises
        ------
        GeocodeUnavailableError
            If Google cannot answer.
        """
        return self._lookup("location", {"latlng": f"{lat},{lng}", "result_type": REVERSE_RESULT_TYPES})

    def refresh_place(self, place_id: str) -> GeocodeResult:
        """Look up a stored place ID for the refresh job (PLAN §7.3).

        Unlike ``by_place_id``, which treats every unmatched answer as "no match", this keeps ``NOT_FOUND``
        (a retired ID) apart from the rest, because only ``NOT_FOUND`` justifies hiding the display.

        Parameters
        ----------
        place_id : str
            The stored place ID.

        Returns
        -------
        GeocodeResult
            Google's first result. Its ``place_id`` may differ from the one sent, if Google re-issued it.

        Raises
        ------
        PlaceRetiredError
            If Google answers ``NOT_FOUND``.
        PlaceLookupError
            If Google answers ``ZERO_RESULTS`` or ``INVALID_REQUEST``, or ``OK`` with no usable result.
        GeocodeUnavailableError
            If Google cannot answer (network, quota, denied key, malformed response).
        """
        status, results = self._request("place_id", {"place_id": place_id})
        if status == GoogleStatus.OK and results:
            return results[0]
        if status == GoogleStatus.NOT_FOUND:
            raise PlaceRetiredError(f"Geocoding API status {status} for a stored place ID")
        if status in _NO_MATCH_STATUSES or status == GoogleStatus.OK:
            raise PlaceLookupError(f"Geocoding API status {status} with {len(results)} usable results")
        raise GeocodeUnavailableError(f"Geocoding API status {status}")

    def _lookup(self, mode: str, params: Mapping[str, str]) -> list[GeocodeResult]:
        """Call the API and return its results; an unmatched lookup gives an empty list."""
        status, results = self._request(mode, params)
        if status == GoogleStatus.OK:
            return results
        if status in _NO_MATCH_STATUSES:
            return []
        raise GeocodeUnavailableError(f"Geocoding API status {status}")

    def _request(self, mode: str, params: Mapping[str, str]) -> tuple[str, list[GeocodeResult]]:
        """Call the API; return Google's status and parsed results. Logs status and latency, not the key."""
        fields = {**params, "language": LANGUAGE, "key": self._api_key()}
        started = time.perf_counter()
        try:
            response = self._http.request(
                "GET",
                GEOCODE_URL,
                fields=fields,
                timeout=urllib3.Timeout(total=TIMEOUT_SECONDS),
                retries=urllib3.Retry(
                    total=RETRIES,
                    status_forcelist=RETRY_STATUSES,
                    allowed_methods=frozenset({"GET"}),
                    raise_on_status=True,
                ),
            )
        except urllib3.exceptions.HTTPError as exc:
            logger.warning(
                "google.geocode api=geocoding mode=%s error=%s latency_ms=%d",
                mode,
                type(exc).__name__,
                elapsed_ms(started),
            )
            # urllib3's message holds the request URL, key included. "from None" keeps it out of the
            # traceback the router logs; the error type above is all the diagnosis needs.
            raise GeocodeUnavailableError(f"Geocoding API request failed ({type(exc).__name__})") from None
        status, results = self._parse_body(response.status, response.data)
        logger.info(
            "google.geocode api=geocoding mode=%s http_status=%d status=%s results=%d latency_ms=%d",
            mode,
            response.status,
            status,
            len(results),
            elapsed_ms(started),
        )
        return status, results

    @staticmethod
    def _parse_body(http_status: int, data: bytes) -> tuple[str, list[GeocodeResult]]:
        """Validate the response body and return Google's status and the well-formed results."""
        if http_status != HTTPStatus.OK:
            raise GeocodeUnavailableError(f"Geocoding API HTTP {http_status}")
        try:
            body = json.loads(data)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise GeocodeUnavailableError("Geocoding API returned invalid JSON") from exc
        if not isinstance(body, dict) or not isinstance(body.get("status"), str):
            raise GeocodeUnavailableError("Geocoding API response has no status")
        raw_results = body.get("results")
        parsed: Sequence[GeocodeResult | None] = (
            [_parse_result(item) for item in raw_results] if isinstance(raw_results, list) else []
        )
        return str(body["status"]), [result for result in parsed if result is not None]
