"""Read service-account status from the database (``hrbi_service_account``)."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from typing import Any

from hrbi_api.common.logging_config import log_event
from hrbi_api.common.normalization import normalize_name
from hrbi_api.common.parsing import parse_optional_string, parse_timestamp
from hrbi_api.config.data_model import ServiceAccountStatuses, get_data_model
from hrbi_api.models.errors import ConfigurationError
from hrbi_api.models.service_account import ServiceAccountRecord

from .interfaces import QueryRunner
from .sql_repository import SqlRepository, placeholders


class ServiceAccountRepository(SqlRepository):
    """Look up service-account status rows, batched, with a short TTL cache."""

    columns = ("service_account_name", "status", "last_updated", "updated_by")
    table_role = "service_account"

    def __init__(
        self,
        connection: QueryRunner,
        table: str,
        cache_ttl_seconds: int,
        column_aliases: Mapping[str, str] | None = None,
        statuses: ServiceAccountStatuses | None = None,
    ) -> None:
        super().__init__(connection, table, cache_ttl_seconds, column_aliases)
        self._statuses = statuses or get_data_model().statuses.service_account

    def get_service_account(self, service_account_name: str) -> ServiceAccountRecord | None:
        """Return one service account's record, or None when it is not registered."""
        key = normalize_name(service_account_name)
        return self.get_service_accounts([key]).get(key)

    def get_service_accounts(self, names: Iterable[str]) -> Mapping[str, ServiceAccountRecord]:
        """Return records keyed by lower-case account name using at most one query."""
        wanted = {normalize_name(name) for name in names if normalize_name(name)}
        found: dict[str, ServiceAccountRecord] = {}
        missing: set[str] = set()
        for key in wanted:
            cached = self.cache_get(key, "service_account")
            if cached is not None:
                found[key] = cached
            else:
                missing.add(key)
        if not missing:
            return found

        ordered = sorted(missing)
        sql = (
            f"SELECT {self.select_list} FROM {self._table} "
            f"WHERE LOWER(TRIM({self.column('service_account_name')})) IN ({placeholders(len(ordered))})"
        )
        rows = self._connection.fetch_all(sql, ordered, operation="service_account.get_service_accounts")
        for row in rows:
            record = self._to_record(row)
            key = normalize_name(record.service_account_name)
            if key in missing and key not in found:
                found[key] = record
                self._cache.set(key, record)
        log_event(logging.INFO, "service_account_rows_loaded", requested=len(wanted), row_count=len(rows))
        return found

    def _to_record(self, row: Mapping[str, Any]) -> ServiceAccountRecord:
        name = str(row.get("service_account_name") or "")
        try:
            return ServiceAccountRecord(
                service_account_name=name.strip(),
                status=(parse_optional_string(row.get("status")) or self._statuses.revoked).upper(),
                last_updated=parse_timestamp(row.get("last_updated")),
                updated_by=parse_optional_string(row.get("updated_by")),
            )
        except (ValueError, TypeError) as exc:
            log_event(
                logging.ERROR,
                "service_account_row_invalid",
                exc_info=True,
                service_account=name,
                error_type=type(exc).__name__,
            )
            raise ConfigurationError(f"Service account data is invalid for {name or 'unknown'}.") from exc
