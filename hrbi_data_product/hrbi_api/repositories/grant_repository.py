"""Read approved access grants from the database (``hrbi_access_grant``)."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from hrbi_api.common.logging_config import log_event
from hrbi_api.common.normalization import normalize_name
from hrbi_api.common.parsing import (
    parse_dict_list,
    parse_int,
    parse_optional_string,
    parse_string_list,
    parse_timestamp,
)
from hrbi_api.config.data_model import GrantStatuses, get_data_model
from hrbi_api.models.errors import ConfigurationError
from hrbi_api.models.grant import GrantRecord

from .interfaces import QueryRunner
from .sql_repository import SqlRepository


class GrantRepository(SqlRepository):
    """Look up grants by consumer, product, version, and interface, with a short TTL cache."""

    columns = (
        "grant_id",
        "consumer_account",
        "data_product_name",
        "config_version",
        "api_version",
        "interfaces",
        "bulk_formats",
        "columns",
        "base_filters",
        "service_account_name",
        "status",
        "snowflake_role",
        "approval_ref",
        "contract_version",
        "effective_from",
        "approved_by",
        "approved_at",
        "last_updated",
        "updated_by",
    )

    table_role = "grant"

    def __init__(
        self,
        connection: QueryRunner,
        table: str,
        cache_ttl_seconds: int,
        column_aliases: Mapping[str, str] | None = None,
        statuses: GrantStatuses | None = None,
    ) -> None:
        super().__init__(connection, table, cache_ttl_seconds, column_aliases)
        self._statuses = statuses or get_data_model().statuses.grant

    def find_matching_grants(
        self,
        consumer_account: str,
        data_product_name: str,
        config_version: int,
        api_version: str,
        requested_interface: str,
    ) -> list[GrantRecord]:
        """Return ACTIVE grants for the consumer, product, versions and interface."""
        cache_key = (
            "matching",
            normalize_name(consumer_account),
            normalize_name(data_product_name),
            int(config_version),
            normalize_name(api_version),
            normalize_name(requested_interface),
        )
        cached = self.cache_get(cache_key, "matching_grants")
        if cached is not None:
            return cached
        c = self.column
        sql = (
            f"SELECT {self.select_list} FROM {self._table} "
            f"WHERE UPPER(TRIM({c('status')})) = ? "
            f"AND LOWER(TRIM({c('consumer_account')})) = ? "
            f"AND LOWER(TRIM({c('data_product_name')})) = ? "
            f"AND {c('config_version')} = ? "
            f"AND LOWER(TRIM({c('api_version')})) = ? "
            f"ORDER BY {c('grant_id')}"
        )
        rows = self._connection.fetch_all(
            sql,
            [self._statuses.active.upper(), cache_key[1], cache_key[2], cache_key[3], cache_key[4]],
            operation="grant.find_matching_grants",
        )
        grants = self._with_interface([self._to_record(row) for row in rows], requested_interface)
        self._cache.set(cache_key, grants)
        log_event(logging.INFO, "grant_rows_loaded", query="matching", row_count=len(rows), grant_count=len(grants))
        return grants

    def find_consumer_grants(self, consumer_account: str, requested_interface: str) -> list[GrantRecord]:
        """Return every grant (any status) a consumer holds that includes the interface."""
        cache_key = ("consumer", normalize_name(consumer_account), normalize_name(requested_interface))
        cached = self.cache_get(cache_key, "consumer_grants")
        if cached is not None:
            return cached
        c = self.column
        sql = (
            f"SELECT {self.select_list} FROM {self._table} "
            f"WHERE LOWER(TRIM({c('consumer_account')})) = ? ORDER BY {c('grant_id')}"
        )
        rows = self._connection.fetch_all(sql, [cache_key[1]], operation="grant.find_consumer_grants")
        grants = self._with_interface([self._to_record(row) for row in rows], requested_interface)
        self._cache.set(cache_key, grants)
        log_event(logging.INFO, "grant_rows_loaded", query="consumer", row_count=len(rows), grant_count=len(grants))
        return grants

    @staticmethod
    def _with_interface(grants: list[GrantRecord], requested_interface: str) -> list[GrantRecord]:
        wanted = normalize_name(requested_interface)
        return [g for g in grants if wanted in {normalize_name(item) for item in g.interfaces}]

    def _to_record(self, row: Mapping[str, Any]) -> GrantRecord:
        grant_id = str(row.get("grant_id") or "")
        try:
            return GrantRecord(
                grant_id=grant_id,
                consumer_account=str(row["consumer_account"]).strip(),
                data_product_name=str(row["data_product_name"]).strip(),
                config_version=parse_int(row.get("config_version")),
                api_version=str(row["api_version"]).strip(),
                interfaces=parse_string_list(row.get("interfaces")),
                bulk_formats=parse_string_list(row.get("bulk_formats")),
                columns=parse_string_list(row.get("columns")),
                base_filters=parse_dict_list(row.get("base_filters")),
                service_account=parse_optional_string(row.get("service_account_name")),
                status=(parse_optional_string(row.get("status")) or self._statuses.pending).upper(),
                snowflake_role=parse_optional_string(row.get("snowflake_role")),
                approval_ref=parse_optional_string(row.get("approval_ref")),
                contract_version=parse_optional_string(row.get("contract_version")),
                effective_from=parse_timestamp(row.get("effective_from")),
                approved_by=parse_optional_string(row.get("approved_by")),
                approved_at=parse_timestamp(row.get("approved_at")),
                last_updated=parse_timestamp(row.get("last_updated")),
                updated_by=parse_optional_string(row.get("updated_by")),
            )
        except (KeyError, ValueError, TypeError, OverflowError) as exc:
            log_event(
                logging.ERROR, "grant_row_invalid", exc_info=True, grant_id=grant_id, error_type=type(exc).__name__
            )
            raise ConfigurationError(f"Grant data is invalid for grant {grant_id or 'unknown'}.") from exc
