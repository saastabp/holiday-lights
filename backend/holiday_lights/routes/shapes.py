"""JSON shapes of displays and notes, shared by the routes that return them."""

from __future__ import annotations

from holiday_lights.store import DisplayEntry, Note, iso_utc

ELLIPSIS = "…"


def summarize(text: str, max_chars: int) -> str:
    """Shorten text to at most ``max_chars`` characters, at a word boundary where possible.

    Parameters
    ----------
    text : str
        Normalised note text.
    max_chars : int
        Longest result, ellipsis included.

    Returns
    -------
    str
        The text, or its start followed by an ellipsis.

    Examples
    --------
    >>> summarize("Huge reindeer on the roof and a lit palm", 20)
    'Huge reindeer on…'
    """
    if len(text) <= max_chars:
        return text
    cut = text[: max_chars - len(ELLIPSIS)]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip() + ELLIPSIS


def display_json(entry: DisplayEntry, summary_max_chars: int) -> dict[str, object]:
    """Return the list form of a display on the map: location, counts and a short summary.

    Parameters
    ----------
    entry : DisplayEntry
        A visible display with coordinates, and its notes.
    summary_max_chars : int
        Longest summary.

    Returns
    -------
    dict of str to object
        ``{placeId, lat, lng, noteCount, photoCount, summary?}``; counts and summary use visible notes only.

    Raises
    ------
    ValueError
        If the display is not on the map (hidden, or without coordinates).
    """
    coords = entry.display.map_coords()
    if coords is None:
        raise ValueError(f"display {entry.display.place_id} is not on the map")
    notes = entry.visible_notes()
    body: dict[str, object] = {
        "placeId": entry.display.place_id,
        "lat": coords.lat,
        "lng": coords.lng,
        "noteCount": len(notes),
        "photoCount": entry.display.photo_count,
    }
    if notes:
        body["summary"] = summarize(notes[0].text, summary_max_chars)
    return body


def note_json(note: Note) -> dict[str, object]:
    """Return the JSON form of a note.

    Parameters
    ----------
    note : Note
        The note.

    Returns
    -------
    dict of str to object
        ``{id, text, createdAt}``.
    """
    return {"id": note.note_id, "text": note.text, "createdAt": iso_utc(note.created_at)}
