"""Claude credentials through Workload Identity Federation: no API key anywhere (PLAN §7.2, §9).

The Lambda role asks STS for a signed web identity token; the SDK exchanges it with Anthropic for a
short-lived access token, and calls the provider again whenever that token needs refreshing.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING

import anthropic
from anthropic import WorkloadIdentityCredentials

from holiday_lights.config import AnthropicIds, ConfigError

if TYPE_CHECKING:
    from mypy_boto3_sts import STSClient

logger = logging.getLogger(__name__)

AUDIENCE = "https://api.anthropic.com"
SIGNING_ALGORITHM = "RS256"
# STS allows 60 to 3600 s; the SDK exchanges the token at once, so a short life is enough.
IDENTITY_TOKEN_SECONDS = 900
# Each of these comes before federation in the SDK's credential order (or sends requests elsewhere), so
# one set by mistake would silently replace it; start-up refuses instead.
SHADOWING_ENV_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE", "ANTHROPIC_BASE_URL")
# Inside the processor's 60 s Lambda timeout: two attempts of 20 s, plus the token exchange.
REQUEST_TIMEOUT_SECONDS = 20.0
MAX_RETRIES = 1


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


def build_claude_client(token_provider: Callable[[], str], ids: AnthropicIds) -> anthropic.Anthropic:
    """Return a Claude client that authenticates through Workload Identity Federation.

    Parameters
    ----------
    token_provider : Callable[[], str]
        Returns a fresh identity token (``sts_token_provider``).
    ids : AnthropicIds
        Federation rule, organization and service account. The rule covers one workspace, so none is
        named.

    Returns
    -------
    anthropic.Anthropic
        The client, with the timeout and retries the processor's time limit allows.
    """
    credentials = WorkloadIdentityCredentials(
        identity_token_provider=token_provider,
        federation_rule_id=ids.federation_rule_id,
        organization_id=ids.organization_id,
        service_account_id=ids.service_account_id,
    )
    return anthropic.Anthropic(
        credentials=credentials, timeout=REQUEST_TIMEOUT_SECONDS, max_retries=MAX_RETRIES
    )
