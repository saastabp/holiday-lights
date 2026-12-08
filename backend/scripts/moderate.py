"""Owner moderation CLI: reports, displays, notes and the block list (PLAN §7.4).

Run it through ``scripts/moderate`` from the repository root, for example::

    scripts/moderate --stage prod reports
    scripts/moderate --stage prod show <placeId>
    scripts/moderate --stage prod hide note <placeId> <noteId>
    scripts/moderate --stage prod delete display <placeId>
    scripts/moderate --stage prod block <clientHash> --reason "spam notes"
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

import boto3

from holiday_lights.config import load_shared_settings
from holiday_lights.rate_limit import CLIENT_HASH_HEX_CHARS
from holiday_lights.season import season_for
from holiday_lights.store import Block, Store, Visibility, display_sk, iso_utc, note_sk

logger = logging.getLogger("moderate")

REPO_ROOT = Path(__file__).resolve().parents[2]
PARAMS_DIR = REPO_ROOT / "infra" / "params"
DEFAULT_PROFILE = "living"
TABLE_OUTPUT = "TableName"
STAGES = ("dev", "prod")
DISPLAY = "display"
NOTE = "note"
TARGETS = (DISPLAY, NOTE)
CLIENT_HASH_PATTERN = re.compile(rf"[0-9a-f]{{{CLIENT_HASH_HEX_CHARS}}}")
CONFIRM_ANSWERS = ("y", "yes")


class CliError(Exception):
    """A problem to report to the owner without a traceback."""


def _out(line: str) -> None:
    """Write one line of results to stdout."""
    sys.stdout.write(f"{line}\n")


def _stage_params(stage: str) -> dict[str, object]:
    """Read infra/params/<stage>.json."""
    path = PARAMS_DIR / f"{stage}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CliError(f"cannot read {path}") from exc
    if not isinstance(data, dict):
        raise CliError(f"{path} must hold a JSON object")
    return data


def _connect(stage: str, profile: str) -> Store:
    """Find the stage's table from its stack outputs and return a store for it."""
    params = _stage_params(stage)
    region = params.get("awsRegion")
    stack = params.get("stackName")
    if not isinstance(region, str) or not isinstance(stack, str):
        raise CliError(f"infra/params/{stage}.json needs awsRegion and stackName")
    session = boto3.session.Session(profile_name=profile, region_name=region)
    stacks = session.client("cloudformation").describe_stacks(StackName=stack)["Stacks"]
    outputs = {o.get("OutputKey"): o.get("OutputValue") for o in stacks[0].get("Outputs", [])}
    table = outputs.get(TABLE_OUTPUT)
    if not table:
        raise CliError(f"stack {stack} has no {TABLE_OUTPUT} output")
    return Store(session.client("dynamodb"), table)


def _current_season() -> int:
    """Return the current season from the shared settings."""
    season = load_shared_settings().season
    return season_for(datetime.now(UTC), season.timezone, season.start_month)


def _target_key(target: str, ids: Sequence[str]) -> str:
    """Return the sort key of a display (``<placeId>``) or a note (``<placeId> <noteId>``)."""
    if target == DISPLAY:
        if len(ids) != 1:
            raise CliError("display needs exactly one argument: <placeId>")
        return display_sk(ids[0])
    if len(ids) != 2:  # noqa: PLR2004 -- the two parts of a note's key
        raise CliError("note needs two arguments: <placeId> <noteId>")
    return note_sk(ids[0], ids[1])


def _client_hash(value: str) -> str:
    """Check a client hash as shown by ``show`` and ``reports``."""
    if not CLIENT_HASH_PATTERN.fullmatch(value):
        raise CliError(f"a client hash is {CLIENT_HASH_HEX_CHARS} lowercase hex characters, as `show` prints")
    return value


def _confirm(question: str, assume_yes: bool) -> None:
    """Ask before something that cannot be undone, unless ``--yes`` was given."""
    if assume_yes:
        return
    if input(f"{question} [y/N] ").strip().lower() not in CONFIRM_ANSWERS:
        raise CliError("cancelled; nothing was changed")


# ---------------------------------------------------------------- commands


def list_reports(store: Store, season: int, show_all: bool) -> None:
    """Print reports, unresolved only unless asked for all.

    Parameters
    ----------
    store : Store
        Table access.
    season : int
        Season year.
    show_all : bool
        Include resolved reports.
    """
    reports = [r for r in store.reports(season) if show_all or not r.resolved]
    if not reports:
        _out(f"No {'' if show_all else 'open '}reports for season {season}.")
        return
    for report in reports:
        target = f"{report.target_type} {report.target_id or ''}".rstrip()
        state = "resolved" if report.resolved else "open"
        _out(f"{report.report_id}  {state:<8} {report.reason:<15} {target}")
        _out(f"    place={report.place_id}  reporter={report.client_hash}")
        if report.details:
            _out(f"    {report.details}")


def resolve_report(store: Store, season: int, report_id: str) -> None:
    """Mark a report as dealt with, so ``reports`` stops listing it.

    Parameters
    ----------
    store : Store
        Table access.
    season : int
        Season the report was made in.
    report_id : str
        The report's ID, as ``reports`` prints it.

    Raises
    ------
    CliError
        If there is no such report.
    """
    if not store.resolve_report(season, report_id):
        raise CliError(f"no report {report_id} in season {season}")
    _out(f"Report {report_id} resolved.")


def show_display(store: Store, season: int, place_id: str) -> None:
    """Print a display and all its notes, hidden ones included, with their authors' client hashes.

    Parameters
    ----------
    store : Store
        Table access.
    season : int
        Season year.
    place_id : str
        The display's place ID.

    Raises
    ------
    CliError
        If there is no such display.
    """
    entry = store.display_entry(season, place_id)
    if entry is None:
        raise CliError(f"no display {place_id} in season {season}")
    display = entry.display
    coords = (
        f"{display.coords.lat},{display.coords.lng} (fetched {iso_utc(display.coords.geocoded_at)})"
        if display.coords is not None
        else "none (Google retired the place ID)"
    )
    _out(f"Display {place_id} (season {season})")
    _out(f"    status={display.status}  notes={display.note_count}  photos={display.photo_count}")
    _out(f"    coordinates={coords}")
    _out(f"    added={iso_utc(display.created_at)}  by={display.client_hash}")
    for note in entry.notes:
        _out(f"  note {note.note_id}  {note.status:<7} {iso_utc(note.created_at)}  by={note.client_hash}")
        _out(f"    {note.text}")


def set_visibility(store: Store, season: int, target: str, ids: Sequence[str], status: Visibility) -> None:
    """Hide or show one display or note.

    Parameters
    ----------
    store : Store
        Table access.
    season : int
        Season year.
    target : str
        ``display`` or ``note``.
    ids : Sequence of str
        ``<placeId>`` for a display; ``<placeId> <noteId>`` for a note.
    status : Visibility
        The new status.

    Raises
    ------
    CliError
        If the arguments are wrong, the item does not exist, or a display to show has no coordinates.
    """
    sort_key = _target_key(target, ids)
    if target == DISPLAY and status is Visibility.VISIBLE:
        display = store.get_display(season, ids[0])
        if display is not None and display.coords is None:
            raise CliError(
                f"display {ids[0]} has no coordinates (Google retired its place ID), so it can't be shown"
            )
    if not store.set_status(season, sort_key, status):
        raise CliError(f"no {target} found for {' '.join(ids)} in season {season}")
    _out(f"{target} {' '.join(ids)} is now {status} (season {season}).")


def delete_item(store: Store, season: int, target: str, ids: Sequence[str], assume_yes: bool) -> None:
    """Delete a display with all its notes, or one note.

    Parameters
    ----------
    store : Store
        Table access.
    season : int
        Season year.
    target : str
        ``display`` or ``note``.
    ids : Sequence of str
        ``<placeId>`` for a display; ``<placeId> <noteId>`` for a note.
    assume_yes : bool
        Skip the confirmation question.

    Raises
    ------
    CliError
        If the arguments are wrong, the owner says no, or the item does not exist.
    """
    _target_key(target, ids)
    if target == DISPLAY:
        _confirm(f"Delete display {ids[0]} and all its notes from season {season}?", assume_yes)
        deleted = store.delete_display(season, ids[0])
        if deleted == 0:
            raise CliError(f"no display {ids[0]} in season {season}")
        _out(f"Deleted display {ids[0]} and {deleted - 1} notes (season {season}).")
        return
    _confirm(f"Delete note {ids[1]} of display {ids[0]} from season {season}?", assume_yes)
    if not store.delete_note(season, ids[0], ids[1]):
        raise CliError(f"no note {ids[1]} on display {ids[0]} in season {season}")
    _out(f"Deleted note {ids[1]} (season {season}).")


def block_client(store: Store, client_hash: str, reason: str, now: datetime) -> None:
    """Block a client from every write until the salt changes at the next season.

    Parameters
    ----------
    store : Store
        Table access.
    client_hash : str
        Hashed client IP, as ``show`` or ``reports`` prints it.
    reason : str
        Why, for the record.
    now : datetime
        The current time.

    Raises
    ------
    CliError
        If the hash is malformed.
    """
    store.put_block(Block(_client_hash(client_hash), reason, now))
    _out(f"Blocked {client_hash}. Its writes are refused within a few seconds.")


def unblock_client(store: Store, client_hash: str) -> None:
    """Remove a client's block.

    Parameters
    ----------
    store : Store
        Table access.
    client_hash : str
        Hashed client IP.

    Raises
    ------
    CliError
        If the hash is malformed or the client is not blocked.
    """
    if not store.delete_block(_client_hash(client_hash)):
        raise CliError(f"{client_hash} is not blocked")
    _out(f"Unblocked {client_hash}.")


def list_blocks(store: Store) -> None:
    """Print every blocked client.

    Parameters
    ----------
    store : Store
        Table access.
    """
    blocks = store.blocks()
    if not blocks:
        _out("No clients are blocked.")
        return
    for block in blocks:
        _out(f"{block.client_hash}  {iso_utc(block.created_at)}  {block.reason}")


# ---------------------------------------------------------------- command line


def build_parser() -> argparse.ArgumentParser:
    """Return the command-line parser.

    Returns
    -------
    argparse.ArgumentParser
        Parser for every command.
    """
    parser = argparse.ArgumentParser(prog="scripts/moderate", description=__doc__.splitlines()[0])
    parser.add_argument("--stage", choices=STAGES, required=True)
    parser.add_argument("--profile", default=DEFAULT_PROFILE, help="AWS profile (default: %(default)s)")
    parser.add_argument("--season", type=int, help="season year (default: the current season)")
    commands = parser.add_subparsers(dest="command", required=True)

    reports = commands.add_parser("reports", help="list open reports")
    reports.add_argument("--all", action="store_true", help="include resolved reports")
    commands.add_parser("resolve", help="mark a report as dealt with").add_argument("report_id")
    commands.add_parser("show", help="show a display with all its notes").add_argument("place_id")
    ids_help = "<placeId> for a display; <placeId> <noteId> for a note"
    for name in ("hide", "unhide"):
        command = commands.add_parser(name, help=f"{name} a display or a note")
        command.add_argument("target", choices=TARGETS)
        command.add_argument("ids", nargs="+", help=ids_help)
    delete = commands.add_parser("delete", help="delete a display (and its notes) or a note; can't be undone")
    delete.add_argument("target", choices=TARGETS)
    delete.add_argument("ids", nargs="+", help=ids_help)
    delete.add_argument("--yes", action="store_true", help="don't ask for confirmation")
    block = commands.add_parser("block", help="refuse every write from a client hash")
    block.add_argument("client_hash")
    block.add_argument("--reason", required=True)
    commands.add_parser("unblock", help="remove a block").add_argument("client_hash")
    commands.add_parser("blocks", help="list blocked client hashes")
    return parser


def _commands(args: argparse.Namespace, season: int) -> Mapping[str, Callable[[Store], None]]:
    """Map each command name to what it does with the parsed arguments."""
    return {
        "reports": lambda store: list_reports(store, season, args.all),
        "resolve": lambda store: resolve_report(store, season, args.report_id),
        "show": lambda store: show_display(store, season, args.place_id),
        "hide": lambda store: set_visibility(store, season, args.target, args.ids, Visibility.HIDDEN),
        "unhide": lambda store: set_visibility(store, season, args.target, args.ids, Visibility.VISIBLE),
        "delete": lambda store: delete_item(store, season, args.target, args.ids, args.yes),
        "block": lambda store: block_client(store, args.client_hash, args.reason, datetime.now(UTC)),
        "unblock": lambda store: unblock_client(store, args.client_hash),
        "blocks": list_blocks,
    }


def run(store: Store, argv: Sequence[str]) -> None:
    """Parse arguments and run one command against a store.

    Parameters
    ----------
    store : Store
        Table access (the stage's table, or a test table).
    argv : Sequence of str
        Arguments, ``--stage`` included.

    Raises
    ------
    CliError
        If the command fails in an expected way.
    """
    args = build_parser().parse_args(argv)
    season = args.season or _current_season()
    _commands(args, season)[args.command](store)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI.

    Parameters
    ----------
    argv : Sequence of str or None, optional
        Arguments; defaults to ``sys.argv[1:]``.

    Returns
    -------
    int
        Exit status: 0 on success, 1 on a reported error.
    """
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    arguments = list(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(arguments)
    try:
        run(_connect(args.stage, args.profile), arguments)
    except CliError as exc:
        logger.error("%s", exc)  # noqa: TRY400 -- an expected error; no traceback wanted
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
