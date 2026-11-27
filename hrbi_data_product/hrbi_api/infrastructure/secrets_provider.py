"""Read secrets from AWS Secrets Manager with in-memory caching per execution environment."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Mapping
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from hrbi_api.common.clock import elapsed_ms
from hrbi_api.common.logging_config import log_event
from hrbi_api.common.singleton import SingletonMeta
from hrbi_api.models.errors import ConfigurationError, InternalError, UpstreamUnavailableError

_TRANSIENT_CODES = frozenset(
    {"ThrottlingException", "InternalServiceError", "ServiceUnavailable", "RequestTimeout", "RequestTimeoutException"}
)


class SecretsProvider(metaclass=SingletonMeta):
    """Singleton wrapper over the Secrets Manager client.

    Secret values are cached for the life of the warm container. A caller that detects a rotated credential calls
    ``get_secret_string(..., force_refresh=True)`` to read it again.
    """

    def __init__(self, client: Any | None = None) -> None:
        self._client = client
        self._cache: dict[str, str] = {}
        self._lock = threading.Lock()

    def _secrets_client(self) -> Any:
        if self._client is None:
            import boto3  # Imported lazily so unit tests need no AWS configuration.

            self._client = boto3.client("secretsmanager")
        return self._client

    def get_secret_string(self, secret_id: str, *, force_refresh: bool = False) -> str:
        """Return the secret's string value, reading Secrets Manager on a miss or refresh."""
        with self._lock:
            if not force_refresh and secret_id in self._cache:
                log_event(logging.INFO, "secret_cache_hit", secret_id=secret_id)
                return self._cache[secret_id]
            started = time.perf_counter()
            log_event(logging.INFO, "secret_fetch_started", secret_id=secret_id, forced_refresh=force_refresh)
            try:
                response = self._secrets_client().get_secret_value(SecretId=secret_id)
            except ImportError as exc:
                log_event(
                    logging.ERROR,
                    "third_party_packages_missing",
                    outcome="error",
                    missing_module=getattr(exc, "name", None),
                    hint="boto3 is not available to this function",
                )
                raise ConfigurationError("The database credentials could not be retrieved.") from exc
            except ClientError as exc:
                code = exc.response.get("Error", {}).get("Code", "")
                log_event(
                    logging.ERROR,
                    "secret_fetch_failed",
                    exc_info=True,
                    outcome="error",
                    error_code=code,
                    secret_id=secret_id,
                )
                if code in _TRANSIENT_CODES:
                    raise UpstreamUnavailableError("Credentials could not be retrieved right now.") from exc
                raise ConfigurationError("The database credentials could not be retrieved.") from exc
            except BotoCoreError as exc:
                log_event(
                    logging.ERROR,
                    "secret_fetch_failed",
                    exc_info=True,
                    outcome="error",
                    secret_id=secret_id,
                    error_type=type(exc).__name__,
                )
                raise UpstreamUnavailableError("Credentials could not be retrieved right now.") from exc
            except Exception as exc:  # anything else from the client: unknown cause, so report it as our fault
                log_event(
                    logging.ERROR,
                    "secret_fetch_failed",
                    exc_info=True,
                    outcome="error",
                    secret_id=secret_id,
                    error_type=type(exc).__name__,
                )
                raise InternalError("Credentials could not be retrieved right now.") from exc

            value = response.get("SecretString") if isinstance(response, Mapping) else None
            if not value:
                log_event(logging.ERROR, "secret_has_no_string_value", outcome="error", secret_id=secret_id)
                raise ConfigurationError("The database credentials could not be retrieved.")
            self._cache[secret_id] = value
            log_event(
                logging.INFO,
                "secret_fetched",
                secret_id=secret_id,  # the secret's name; its contents are never logged
                forced_refresh=force_refresh,
                characters=len(value),
                duration_ms=elapsed_ms(started),
            )
            return value
