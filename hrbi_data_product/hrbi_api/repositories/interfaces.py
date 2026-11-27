"""Repository contracts consumed by the services (lets tests and future stores swap in)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Protocol

from hrbi_api.models.config import ConfigRecord
from hrbi_api.models.grant import GrantRecord
from hrbi_api.models.service_account import ServiceAccountRecord


class QueryRunner(Protocol):
    """Runs a read-only statement with ``?`` bound parameters and returns rows as dicts with lower-case keys.

    ``infrastructure.postgres_connection.PostgresConnectionManager`` is the production implementation; tests
    substitute an in-memory store. Repositories depend on this protocol, not on the database driver.
    """

    def fetch_all(self, sql: str, params: Sequence[Any] = (), *, operation: str) -> list[dict[str, Any]]:
        """Execute ``sql`` and return the rows."""
        ...


class GrantRepositoryProtocol(Protocol):
    """Grant lookups needed by the domain services."""

    def find_matching_grants(
        self,
        consumer_account: str,
        data_product_name: str,
        config_version: int,
        api_version: str,
        requested_interface: str,
    ) -> list[GrantRecord]:
        """Return ACTIVE grants matching consumer, product, versions and interface."""
        ...

    def find_consumer_grants(self, consumer_account: str, requested_interface: str) -> list[GrantRecord]:
        """Return a consumer's grants (any status) that include the interface."""
        ...


class ConfigRepositoryProtocol(Protocol):
    """Config Store lookups needed by the domain services."""

    def get_active_config(self, data_product_name: str, config_version: int) -> ConfigRecord | None:
        """Return the active config for one product version, if any."""
        ...

    def get_active_configs(self, keys: Iterable[tuple[str, int]]) -> Mapping[tuple[str, int], ConfigRecord]:
        """Return active configs keyed by ``(normalized product name, config version)``."""
        ...


class ServiceAccountRepositoryProtocol(Protocol):
    """Service-account status lookups needed by the domain services."""

    def get_service_account(self, service_account_name: str) -> ServiceAccountRecord | None:
        """Return one service account's record, if present."""
        ...

    def get_service_accounts(self, names: Iterable[str]) -> Mapping[str, ServiceAccountRecord]:
        """Return records keyed by the normalized (lower-case) account name."""
        ...
