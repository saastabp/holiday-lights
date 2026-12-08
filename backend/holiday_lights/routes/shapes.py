"""JSON shapes of displays, notes and photos, shared by the routes that return them."""

from __future__ import annotations

from holiday_lights.media import public_path
from holiday_lights.store import DisplayEntry, Note, Photo, iso_utc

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
    """Return the list form of a display on the map: location, counts, a short summary and a thumbnail.

    The summary is the caption of the first approved photo, or without one the start of the first visible
    note; ``thumbUrl`` is that photo's thumbnail (PLAN §7.2). Both are worked out here, never stored.

    Parameters
    ----------
    entry : DisplayEntry
        A visible display with coordinates, and its notes and photos.
    summary_max_chars : int
        Longest summary.

    Returns
    -------
    dict of str to object
        ``{placeId, lat, lng, noteCount, photoCount, summary?, thumbUrl?}``; counts use what is shown.

    Raises
    ------
    ValueError
        If the display is not on the map (hidden, or without coordinates).
    """
    coords = entry.display.map_coords()
    if coords is None:
        raise ValueError(f"display {entry.display.place_id} is not on the map")
    notes = entry.visible_notes()
    photos = entry.approved_photos()
    body: dict[str, object] = {
        "placeId": entry.display.place_id,
        "lat": coords.lat,
        "lng": coords.lng,
        "noteCount": len(notes),
        "photoCount": len(photos),
    }
    first_caption = photos[0].caption if photos else None
    if first_caption:
        body["summary"] = summarize(first_caption, summary_max_chars)
    elif notes:
        body["summary"] = summarize(notes[0].text, summary_max_chars)
    if photos:
        body["thumbUrl"] = public_path(photos[0].thumb_key)
    return body


def photo_json(photo: Photo) -> dict[str, object]:
    """Return the JSON form of an approved photo.

    Parameters
    ----------
    photo : Photo
        The photo.

    Returns
    -------
    dict of str to object
        ``{id, url, thumbUrl, caption?}``; the URLs are site paths served by CloudFront.
    """
    body: dict[str, object] = {
        "id": photo.photo_id,
        "url": public_path(photo.full_key),
        "thumbUrl": public_path(photo.thumb_key),
    }
    if photo.caption:
        body["caption"] = photo.caption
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
