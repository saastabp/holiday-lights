"""What the owner CLI prints about displays, notes and photos: details, links and commands to paste.

``scripts.moderate`` reads and changes the table; this module only formats what it found. Every printed
command is one of that CLI's own, quoted so it pastes as is (``owner_commands``), and the tests parse each
one back through its parser, so the two can't drift apart.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from holiday_lights.media import MediaBucket
from holiday_lights.owner_commands import moderate_command
from holiday_lights.site_links import map_url, photo_view_url
from holiday_lights.store import (
    Display,
    DisplayEntry,
    Note,
    Photo,
    PhotoStatus,
    Screening,
    Visibility,
    iso_utc,
)

SCREENING_REASONS_SEPARATOR = "; "
# What hide, unhide and delete act on; the CLI's parser takes the same words.
DISPLAY = "display"
NOTE = "note"
PHOTO = "photo"
# Detail lines under a display, note or photo: indented, with labels padded so the values line up.
DETAIL_INDENT = "    "
LABEL_WIDTH = len("approve: ")
# `show` indents the notes and photos under their display.
NESTED_INDENT = "  "
# Status columns as wide as the longest status, so the times after them line up.
NOTE_STATUS_WIDTH = max(len(status) for status in Visibility)
PHOTO_STATUS_WIDTH = max(len(status) for status in PhotoStatus)

type Post = Note | Photo
# A command to print: its label (what it does) and its words after --stage and --season.
type Command = tuple[str, Sequence[str]]


def _block_words(client_hash: str, what: str) -> tuple[str, ...]:
    """Return a block command's words, with a reason naming what the client wrote (the owner may edit it)."""
    return ("block", client_hash, "--reason", what)


def _display_commands(display: Display) -> list[Command]:
    """Return the commands that apply to a display: hide or unhide, delete, and block its author."""
    place_id = display.place_id
    commands: list[Command] = []
    if display.status is Visibility.VISIBLE:
        commands.append(("hide", ("hide", DISPLAY, place_id)))
    elif display.coords is not None:
        commands.append(("unhide", ("unhide", DISPLAY, place_id)))
    commands.append(("delete", ("delete", DISPLAY, place_id)))
    commands.append(("block", _block_words(display.client_hash, f"display {place_id}")))
    return commands


def _note_commands(note: Note) -> list[Command]:
    """Return the commands that apply to a note: hide or unhide, delete, and block its author."""
    ids = (note.place_id, note.note_id)
    toggle = "hide" if note.status is Visibility.VISIBLE else "unhide"
    return [
        (toggle, (toggle, NOTE, *ids)),
        ("delete", ("delete", NOTE, *ids)),
        ("block", _block_words(note.client_hash, f"note {note.note_id} on {note.place_id}")),
    ]


def _photo_commands(photo: Photo) -> list[Command]:
    """Return the commands that apply to a photo: approve and reject in review, delete, block its author."""
    ids = (photo.place_id, photo.photo_id)
    commands: list[Command] = []
    if photo.status is PhotoStatus.REVIEW:
        commands.extend([("approve", ("approve", *ids)), ("reject", ("reject", *ids))])
    commands.append(("delete", ("delete", PHOTO, *ids)))
    commands.append(("block", _block_words(photo.client_hash, f"photo {photo.photo_id} on {photo.place_id}")))
    return commands


@dataclass(frozen=True)
class Listing:
    """Prints one season's displays, notes and photos on a stage, with their links and commands to paste.

    Parameters
    ----------
    stage : str
        The stage the printed commands name.
    season : int
        The season the printed commands and links name.
    current_season : int
        Today's season: a map link names its season only for a past one, as the site's own links do.
    site_url : str
        The stage's site, for map and photo links.
    media : MediaBucket
        Signs the hour-long links to photos in review.
    write : Callable[[str], None]
        Writes one line of output.
    """

    stage: str
    season: int
    current_season: int
    site_url: str
    media: MediaBucket
    write: Callable[[str], None]

    def display_entry(self, entry: DisplayEntry) -> None:
        """Print a display, then every note and photo under it, hidden and unapproved ones included.

        Parameters
        ----------
        entry : DisplayEntry
            The display with its notes and photos.
        """
        display = entry.display
        coords = (
            f"{display.coords.lat},{display.coords.lng} (fetched {iso_utc(display.coords.geocoded_at)})"
            if display.coords is not None
            else "none (Google retired the place ID)"
        )
        self.write(f"Display {display.place_id} (season {self.season})")
        counts = f"notes={display.note_count}  photos={display.photo_count}"
        self.write(f"{DETAIL_INDENT}status={display.status}  {counts}")
        self.write(f"{DETAIL_INDENT}coordinates={coords}")
        self.write(f"{DETAIL_INDENT}added={iso_utc(display.created_at)}  by={display.client_hash}")
        if display.map_coords() is not None:
            self._detail("map", self._map_link(display.place_id))
        self._commands(_display_commands(display))
        # The display's map link above serves its notes too.
        for note in entry.notes:
            self._note(note, f"{NESTED_INDENT}note {note.note_id}", None)
        for photo in entry.photos:
            self._photo(photo, f"{NESTED_INDENT}photo {photo.photo_id}")

    def posts(self, posts: Sequence[tuple[Display, Post]]) -> None:
        """Print notes and photos from anywhere in the season, in the order given, each with its place ID.

        A note gets its display's map link when the display is on the map.

        Parameters
        ----------
        posts : Sequence of (Display, Note or Photo)
            Each note or photo with its display.
        """
        for display, post in posts:
            if isinstance(post, Note):
                link = self._map_link(post.place_id) if display.map_coords() is not None else None
                self._note(post, f"note {post.place_id} {post.note_id}", link)
            else:
                self._photo(post, f"photo {post.place_id} {post.photo_id}")

    def review_photo(self, photo: Photo) -> None:
        """Print a photo waiting for review: screening's verdict, the suggested caption, link and commands.

        Parameters
        ----------
        photo : Photo
            A photo in review.
        """
        self.write(f"{photo.place_id} {photo.photo_id}  {iso_utc(photo.created_at)}  by={photo.client_hash}")
        if photo.screening is not None:
            self._verdict(photo.screening)
        if photo.caption:
            self.write(f"{DETAIL_INDENT}suggested caption: {photo.caption}")
        self._view_link(photo)
        self._commands(_photo_commands(photo))

    def held_note(self, display: Display, note: Note) -> None:
        """Print a note screening held for review: Claude's verdict, the text, its map link and commands.

        Parameters
        ----------
        display : Display
            The note's display; its map link is printed when it is on the map.
        note : Note
            A held note.
        """
        link = self._map_link(note.place_id) if display.map_coords() is not None else None
        self._note(note, f"note {note.place_id} {note.note_id}", link, note.screening)

    def _verdict(self, screening: Screening) -> None:
        """Print how an item was screened: mode, model, decision, category if any, and reasons."""
        model = f" ({screening.model})" if screening.model else ""
        category = f" ({screening.category})" if screening.category else ""
        reasons = SCREENING_REASONS_SEPARATOR.join(screening.reasons)
        said = f"{screening.decision}{category}: {reasons}"
        self.write(f"{DETAIL_INDENT}screening: {screening.mode}{model} said {said}")

    def _map_link(self, place_id: str) -> str:
        """Return the site's link to a display on the map."""
        return map_url(self.site_url, place_id, self.season, self.current_season)

    def _detail(self, label: str, value: str) -> None:
        """Print one labelled detail line under a display, note or photo."""
        self.write(f"{DETAIL_INDENT}{label + ':':<{LABEL_WIDTH}}{value}")

    def _commands(self, commands: Sequence[Command]) -> None:
        """Print ready-to-paste commands for this stage and season, each labelled with what it does."""
        for label, words in commands:
            self._detail(label, moderate_command(self.stage, self.season, *words))

    def _view_link(self, photo: Photo) -> None:
        """Print a photo's link, if it has a file to look at."""
        view = photo_view_url(self.site_url, self.media, self.season, photo)
        if view is not None:
            self._detail("view", view)

    def _note(
        self, note: Note, heading: str, map_link: str | None, screening: Screening | None = None
    ) -> None:
        """Print a note: heading, status, time, author, any verdict, text, any map link, and commands."""
        added = iso_utc(note.created_at)
        self.write(f"{heading}  {note.status:<{NOTE_STATUS_WIDTH}} {added}  by={note.client_hash}")
        if screening is not None:
            self._verdict(screening)
        self.write(f"{DETAIL_INDENT}{note.text}")
        if map_link is not None:
            self._detail("map", map_link)
        self._commands(_note_commands(note))

    def _photo(self, photo: Photo, heading: str) -> None:
        """Print a photo: heading, status, time and author, then caption, view link if any and commands."""
        added = iso_utc(photo.created_at)
        self.write(f"{heading}  {photo.status:<{PHOTO_STATUS_WIDTH}} {added}  by={photo.client_hash}")
        if photo.caption:
            self.write(f"{DETAIL_INDENT}{photo.caption}")
        self._view_link(photo)
        self._commands(_photo_commands(photo))
