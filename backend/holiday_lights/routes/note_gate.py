"""The note screening step both note routes run before they save anything, and what follows a save (§7.5).

``screen_note`` runs after the rate limit and validation and before the Google lookup or any write: a
rejected note stops the request with nothing saved. ``new_note`` builds the note to save from the result,
and ``note_saved`` counts, logs and notifies once it is saved.

A note's text and Claude's reasons are never logged; the owner notice for a held note carries both
(PLAN §7.5, §11).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from holiday_lights.config import NoteScreeningMode
from holiday_lights.context import AppContext
from holiday_lights.errors import ApiError, ErrorCode
from holiday_lights.note_screening import NoteScreeningResult, daily_cap_result
from holiday_lights.obs import Metric
from holiday_lights.owner_commands import moderate_command
from holiday_lights.screening_outcomes import Basis, Decision
from holiday_lights.store import CAP_COUNTER_KEEP_DAYS, NOTE_SCREENING_CAP_PK, Note, Visibility, new_item_id

logger = logging.getLogger(__name__)

REJECTED_MESSAGE = (
    "This note can't be posted. Notes are about the lights: no ads, links, contact details, swearing or "
    "offensive language."
)
HELD_NOTICE = "note held for review"
CAP_NOTICE = "daily note screening cap reached"
# Logged in place of a note ID for a rejected note, which is never saved.
NO_NOTE_ID = "-"
REASONS_SEPARATOR = "; "
NOTE_WORD = "note"


def _within_cap(ctx: AppContext) -> bool:
    """Count one Claude call against today's cap; False once it is used up (telling the owner once)."""
    settings = ctx.config.note_screening
    now = ctx.clock()
    expires = int((now + timedelta(days=CAP_COUNTER_KEEP_DAYS)).timestamp())
    count = ctx.store.increment_counter(NOTE_SCREENING_CAP_PK, ctx.local_day(now), expires)
    if count <= settings.daily_cap:
        return True
    logger.warning("note_screening.capped count=%d cap=%d", count, settings.daily_cap)
    if count == settings.daily_cap + 1:
        ctx.alerts.notify(
            ctx.config.stage,
            CAP_NOTICE,
            f"{settings.daily_cap} notes were screened today, the daily cap. Until midnight Hawaii time, new "
            "notes are held for review without a Claude call.\n\n"
            f"List them with: {moderate_command(ctx.config.stage, ctx.season_of(now), 'notes')}",
        )
    return False


def _log_result(note_id: str, length: int, result: NoteScreeningResult) -> None:
    """Log one note's screening outcome: never its text or Claude's reasons."""
    logger.info(
        "note_screening.result note_id=%s length=%d decision=%s category=%s basis=%s",
        note_id,
        length,
        result.decision,
        result.category,
        result.basis,
    )


def screen_note(ctx: AppContext, text: str) -> NoteScreeningResult:
    """Screen a note before anything is saved; a rejected note ends the request.

    Parameters
    ----------
    ctx : AppContext
        App context.
    text : str
        The note's normalised text.

    Returns
    -------
    NoteScreeningResult
        ``approve`` (published) or ``review`` (held), including a note held because screening failed or
        the daily cap was reached.

    Raises
    ------
    ApiError
        ``note_rejected`` when Claude rejected the note.
    """
    settings = ctx.config.note_screening
    if settings.mode is NoteScreeningMode.CLAUDE and not _within_cap(ctx):
        result = daily_cap_result(settings.model)
    else:
        result = ctx.note_screener.screen(text)
    if result.basis is Basis.FAILED:
        ctx.metrics.count(Metric.SCREENING_ERRORS)
    if result.decision is Decision.REJECT:
        _log_result(NO_NOTE_ID, len(text), result)
        raise ApiError(ErrorCode.NOTE_REJECTED, REJECTED_MESSAGE)
    return result


def new_note(
    place_id: str, text: str, client_hash: str, now: datetime, result: NoteScreeningResult
) -> Note:
    """Return the note to save: visible when published, hidden with its screening record when held.

    Parameters
    ----------
    place_id : str
        The display's place ID.
    text : str
        The note's normalised text.
    client_hash : str
        The author's hashed client IP.
    now : datetime
        When it was added.
    result : NoteScreeningResult
        Its screening, which was not ``reject``.

    Returns
    -------
    Note
        The note, not yet saved.
    """
    status = Visibility.VISIBLE if result.decision is Decision.APPROVE else Visibility.HIDDEN
    return Note(new_item_id(now), place_id, text, status, now, client_hash, screening=result.record())


def _held_notice(stage: str, season: int, note: Note, result: NoteScreeningResult) -> str:
    """Return the owner notice for a note Claude held: its text, category, reasons and commands."""
    ids = (NOTE_WORD, note.place_id, note.note_id)
    lines = [
        f"Claude held a note for review on display {note.place_id} (season {season}).",
        f"Category: {result.category or 'none (Claude declined to screen it)'}",
        f"Reasons: {REASONS_SEPARATOR.join(result.reasons) or 'none given'}",
        "",
        "Note:",
        note.text,
        "",
        f"Publish it with: {moderate_command(stage, season, 'unhide', *ids)}",
        f"Delete it with: {moderate_command(stage, season, 'delete', *ids)}",
        f"List held notes with: {moderate_command(stage, season, 'notes')}",
    ]
    return "\n".join(lines)


def note_saved(ctx: AppContext, season: int, note: Note, result: NoteScreeningResult) -> None:
    """Count, log and, if Claude itself held it, tell the owner about a note that was just saved.

    Parameters
    ----------
    ctx : AppContext
        App context.
    season : int
        The season it was saved in.
    note : Note
        The saved note.
    result : NoteScreeningResult
        Its screening.
    """
    ctx.metrics.count(Metric.NOTES_CREATED)
    _log_result(note.note_id, len(note.text), result)
    logger.info(
        "notes.added place_id=%s note_id=%s length=%d status=%s",
        note.place_id,
        note.note_id,
        len(note.text),
        note.status,
    )
    if result.notify_owner:
        ctx.alerts.notify(ctx.config.stage, HELD_NOTICE, _held_notice(ctx.config.stage, season, note, result))
