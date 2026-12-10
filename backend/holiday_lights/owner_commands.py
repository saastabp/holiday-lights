"""The owner CLI's commands as ready-to-paste text, for notices and listings to quote (PLAN §7.4)."""

from __future__ import annotations

import shlex

MODERATE_SCRIPT = "scripts/moderate"


def moderate_command(stage: str, season: int, *words: str) -> str:
    """Return a ``scripts/moderate`` command for one stage and season, quoted to paste into a shell.

    Parameters
    ----------
    stage : str
        Deployment stage.
    season : int
        Season year.
    *words : str
        The subcommand and its arguments.

    Returns
    -------
    str
        The command line.

    Examples
    --------
    >>> moderate_command("dev", 2026, "block", "abc", "--reason", "note on a place")
    "scripts/moderate --stage dev --season 2026 block abc --reason 'note on a place'"
    """
    return shlex.join([MODERATE_SCRIPT, "--stage", stage, "--season", str(season), *words])
