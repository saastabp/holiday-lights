"""Owner moderation CLI: list reports, hide or unhide displays and notes (PLAN §7.4).

Run it through ``scripts/moderate`` from the repository root, for example::

    scripts/moderate --stage prod reports
    scripts/moderate --stage prod hide display <placeId>
    scripts/moderate --stage prod hide note <placeId> <noteId>
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import boto3

from holiday_lights.config import load_shared_settings
from holiday_lights.season import season_for
from holiday_lights.store import Store, Visibility, display_sk, iso_utc, note_sk

logger = logging.getLogger("moderate")

REPO_ROOT = Path(__file__).resolve().parents[2]
PARAMS_DIR = REPO_ROOT / "infra" / "params"
DEFAULT_PROFILE = "living"
TABLE_OUTPUT = "TableName"
STAGES = ("dev", "prod")
TARGETS = ("display", "note")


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


def _list_reports(store: Store, season: int, show_all: bool) -> None:
    """Print reports, unresolved only unless asked for all."""
    reports = [r for r in store.reports(season) if show_all or not r.resolved]
    if not reports:
        _out(f"No {'' if show_all else 'open '}reports for season {season}.")
        return
    for report in reports:
        target = f"{report.target_type} {report.target_id or ''}".rstrip()
        _out(f"{iso_utc(report.created_at)}  {report.reason:<15} {target:<45} place={report.place_id}")
        if report.details:
            _out(f"    {report.details}")


def _set_visibility(store: Store, season: int, target: str, ids: Sequence[str], status: Visibility) -> None:
    """Hide or show one display or note."""
    if target == "display":
        if len(ids) != 1:
            raise CliError("display needs exactly one argument: <placeId>")
        sort_key = display_sk(ids[0])
    else:
        if len(ids) != 2:  # noqa: PLR2004 -- the two parts of a note's key
            raise CliError("note needs two arguments: <placeId> <noteId>")
        sort_key = note_sk(ids[0], ids[1])
    if not store.set_status(season, sort_key, status):
        raise CliError(f"no {target} found for {' '.join(ids)} in season {season}")
    _out(f"{target} {' '.join(ids)} is now {status} (season {season}).")


def build_parser() -> argparse.ArgumentParser:
    """Return the command-line parser.

    Returns
    -------
    argparse.ArgumentParser
        Parser for ``reports``, ``hide`` and ``unhide``.
    """
    parser = argparse.ArgumentParser(prog="scripts/moderate", description=__doc__.splitlines()[0])
    parser.add_argument("--stage", choices=STAGES, required=True)
    parser.add_argument("--profile", default=DEFAULT_PROFILE, help="AWS profile (default: %(default)s)")
    parser.add_argument("--season", type=int, help="season year (default: the current season)")
    commands = parser.add_subparsers(dest="command", required=True)
    reports = commands.add_parser("reports", help="list reports")
    reports.add_argument("--all", action="store_true", help="include resolved reports")
    for name in ("hide", "unhide"):
        command = commands.add_parser(name, help=f"{name} a display or a note")
        command.add_argument("target", choices=TARGETS)
        command.add_argument("ids", nargs="+", help="<placeId> for a display; <placeId> <noteId> for a note")
    return parser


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
    args = build_parser().parse_args(argv)
    try:
        store = _connect(args.stage, args.profile)
        season = args.season or _current_season()
        if args.command == "reports":
            _list_reports(store, season, args.all)
        else:
            status = Visibility.HIDDEN if args.command == "hide" else Visibility.VISIBLE
            _set_visibility(store, season, args.target, args.ids, status)
    except CliError as exc:
        logger.error("%s", exc)  # noqa: TRY400 -- an expected error; no traceback wanted
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
