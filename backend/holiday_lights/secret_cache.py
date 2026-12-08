"""Secrets Manager reads with a short in-memory cache. Secret values are never logged."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mypy_boto3_secretsmanager import SecretsManagerClient

logger = logging.getLogger(__name__)

# Picks up a rotated secret within five minutes without a redeploy.
CACHE_SECONDS = 300.0


class SecretError(Exception):
    """A secret is missing, is not a JSON object, or lacks a field."""


class SecretCache:
    """Read JSON secrets, caching each for ``CACHE_SECONDS``.

    Parameters
    ----------
    client : SecretsManagerClient
        Shared Secrets Manager client.
    monotonic : Callable[[], float], optional
        Clock in seconds; injectable for tests.
    """

    def __init__(self, client: SecretsManagerClient, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._client = client
        self._monotonic = monotonic
        self._cache: dict[str, tuple[float, dict[str, str]]] = {}

    def field(self, secret_id: str, name: str) -> str:
        """Return one string field of a JSON secret.

        Parameters
        ----------
        secret_id : str
            Secret name or ARN.
        name : str
            Field name inside the JSON object.

        Returns
        -------
        str
            The field value.

        Raises
        ------
        SecretError
            If the secret cannot be parsed or the field is missing or empty.
        """
        value = self._load(secret_id).get(name)
        if not value:
            raise SecretError(f"secret {secret_id} has no field {name}")
        return value

    def _load(self, secret_id: str) -> dict[str, str]:
        """Return the parsed secret, from cache when fresh."""
        now = self._monotonic()
        cached = self._cache.get(secret_id)
        if cached is not None and now - cached[0] < CACHE_SECONDS:
            return cached[1]
        response = self._client.get_secret_value(SecretId=secret_id)
        try:
            data = json.loads(response.get("SecretString", ""))
        except json.JSONDecodeError as exc:
            raise SecretError(f"secret {secret_id} is not JSON") from exc
        if not isinstance(data, dict):
            raise SecretError(f"secret {secret_id} is not a JSON object")
        fields = {str(key): value for key, value in data.items() if isinstance(value, str)}
        self._cache[secret_id] = (now, fields)
        logger.info("secrets.load secret_id=%s fields=%d", secret_id, len(fields))
        return fields
