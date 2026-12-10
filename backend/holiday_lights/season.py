"""The season-year rule: a season runs from its start month to the month before, in local time."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo


def season_for(moment: datetime, timezone: str, start_month: int) -> int:
    """Return the season year a moment belongs to.

    Months from ``start_month`` to December belong to that year's season; earlier months belong to the
    previous year's season. The month is taken in ``timezone``, not UTC.

    Parameters
    ----------
    moment : datetime
        A timezone-aware moment.
    timezone : str
        IANA time zone name, for example ``"Pacific/Honolulu"``.
    start_month : int
        First month of a season, 1 to 12.

    Returns
    -------
    int
        The season year.

    Raises
    ------
    ValueError
        If ``moment`` is naive or ``start_month`` is out of range.

    Examples
    --------
    >>> from datetime import UTC
    >>> season_for(datetime(2027, 1, 1, 12, tzinfo=UTC), "Pacific/Honolulu", 7)
    2026
    """
    if moment.tzinfo is None:
        raise ValueError("moment must be timezone-aware")
    if not 1 <= start_month <= 12:
        raise ValueError(f"start_month must be 1-12, got {start_month}")
    local = moment.astimezone(ZoneInfo(timezone))
    if local.month >= start_month:
        return local.year
    return local.year - 1


def local_date(moment: datetime, timezone: str) -> str:
    """Return the date of a moment on Kauaʻi, which the daily screening caps count by.

    Parameters
    ----------
    moment : datetime
        Timezone-aware moment.
    timezone : str
        IANA time zone, e.g. ``Pacific/Honolulu``.

    Returns
    -------
    str
        ``yyyy-mm-dd``.

    Raises
    ------
    ValueError
        If ``moment`` is naive.

    Examples
    --------
    >>> from datetime import UTC
    >>> local_date(datetime(2026, 12, 10, 4, tzinfo=UTC), "Pacific/Honolulu")
    '2026-12-09'
    """
    if moment.tzinfo is None:
        raise ValueError("moment must be timezone-aware")
    return moment.astimezone(ZoneInfo(timezone)).date().isoformat()
