"""Region bounds and distances on the Earth's surface."""

from __future__ import annotations

import math
from dataclasses import dataclass

# Mean Earth radius (IUGG), metres.
EARTH_RADIUS_M = 6_371_008.8


@dataclass(frozen=True)
class Bounds:
    """A latitude/longitude box that does not cross the antimeridian.

    Parameters
    ----------
    south, west, north, east : float
        Edges of the box in decimal degrees.
    """

    south: float
    west: float
    north: float
    east: float

    def contains(self, lat: float, lng: float) -> bool:
        """Return whether a point lies inside the box (edges included).

        Parameters
        ----------
        lat, lng : float
            The point in decimal degrees.

        Returns
        -------
        bool
            True when the point is inside or on an edge.
        """
        return self.south <= lat <= self.north and self.west <= lng <= self.east


def distance_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Return the great-circle distance between two points in metres (haversine).

    Parameters
    ----------
    lat1, lng1 : float
        First point in decimal degrees.
    lat2, lng2 : float
        Second point in decimal degrees.

    Returns
    -------
    float
        Distance in metres.

    Examples
    --------
    >>> round(distance_m(22.0, -159.5, 22.0, -159.5))
    0
    """
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(a))
