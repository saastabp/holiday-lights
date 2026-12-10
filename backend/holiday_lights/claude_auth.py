"""Claude credentials through Workload Identity Federation: no API key anywhere (PLAN §7.2, §9).

The Lambda role asks STS for a signed web identity token; the SDK exchanges it with Anthropic for a
short-lived access token, and calls the provider again whenever that token needs refreshing.

The SDK is imported only when a client is built, so the ``api`` Lambda can check its environment at start-up
without loading it (PLAN §7.5).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING

from holiday_lights.config import AnthropicIds, ConfigError

if TYPE_CHECKING:
    import anthropic
    from mypy_boto3_sts import STSClient

logger = logging.getLogger(__name__)

AUDIENCE = "https://api.anthropic.com"
SIGNING_ALGORITHM = "RS256"
# STS allows 60 to 3600 s; the SDK exchanges the token at once, so a short life is enough.
IDENTITY_TOKEN_SECONDS = 900
# Each of these comes before federation in the SDK's credential order (or sends requests elsewhere), so
# one set by mistake would silently replace it; start-up refuses instead.
SHADOWING_ENV_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE", "ANTHROPIC_BASE_URL")


def check_environment(environ: Mapping[str, str]) -> None:
    """Refuse to start if a variable that would override federation is set.

    Parameters
    ----------
    environ : Mapping of str to str
        The process environment.

    Raises
    ------
    ConfigError
        Naming the variables that are set (never their values).
    """
    present = [name for name in SHADOWING_ENV_VARS if environ.get(name)]
    if present:
        raise ConfigError(
            f"{', '.join(present)} must not be set: Claude is reached only through Workload Identity "
            "Federation"
        )


def sts_token_provider(sts: STSClient) -> Callable[[], str]:
    """Return a function that fetches a fresh web identity token for Anthropic from STS.

    Parameters
    ----------
    sts : STSClient
        STS client on the regional endpoint.

    Returns
    -------
    Callable[[], str]
        Called by the SDK on every token exchange; the token is never logged.
    """

    def provide() -> str:
        response = sts.get_web_identity_token(
            Audience=[AUDIENCE], SigningAlgorithm=SIGNING_ALGORITHM, DurationSeconds=IDENTITY_TOKEN_SECONDS
        )
        logger.info("claude_auth.identity_token issued lifetime_s=%d", IDENTITY_TOKEN_SECONDS)
        return response["WebIdentityToken"]

    return provide


def build_claude_client(
    token_provider: Callable[[], str], ids: AnthropicIds, *, timeout_seconds: float, max_retries: int
) -> anthropic.Anthropic:
    """Return a Claude client that authenticates through Workload Identity Federation.

    Parameters
    ----------
    token_provider : Callable[[], str]
        Returns a fresh identity token (``sts_token_provider``).
    ids : AnthropicIds
        Federation rule, organization and service account. The rule covers one workspace, so none is
        named.
    timeout_seconds : float
        Per-attempt timeout, which the caller sets to fit its own time limit.
    max_retries : int
        Retries after a failed attempt.

    Returns
    -------
    anthropic.Anthropic
        The client.
    """
    # Imported here so that importing this module doesn't load the SDK (see the module docstring).
    import anthropic
    from anthropic import WorkloadIdentityCredentials

    credentials = WorkloadIdentityCredentials(
        identity_token_provider=token_provider,
        federation_rule_id=ids.federation_rule_id,
        organization_id=ids.organization_id,
        service_account_id=ids.service_account_id,
    )
    return anthropic.Anthropic(credentials=credentials, timeout=timeout_seconds, max_retries=max_retries)
