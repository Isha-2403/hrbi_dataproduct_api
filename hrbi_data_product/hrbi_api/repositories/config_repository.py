"""Read product configuration from the database Config Store (``hrbi_config_store``)."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from typing import Any

from hrbi_api.common.logging_config import log_event
from hrbi_api.common.normalization import normalize_name
from hrbi_api.common.parsing import (
    parse_bool,
    parse_field_definitions,
    parse_int,
    parse_interface_names,
    parse_optional_string,
    parse_timestamp,
)
from hrbi_api.models.config import ConfigFieldDefinition, ConfigRecord
from hrbi_api.models.errors import ConfigurationError

from .sql_repository import SqlRepository, placeholders

ConfigKey = tuple[str, int]


class ConfigRepository(SqlRepository):
    """Look up active product configuration rows, with batching and a short TTL cache."""

    columns = (
        "data_product_name",
        "config_version",
        "display_name",
        "description",
        "snowflake_database",
        "snowflake_schema",
        "snowflake_object",
        "fields",
        "interfaces",
        "max_shared_filters",
        "max_base_filters",
        "max_records_per_page",
        "bulk_request_max_records",
        "max_rows_per_file",
        "is_active",
        "last_updated",
        "updated_by",
    )

    table_role = "config"

    def get_active_config(self, data_product_name: str, config_version: int) -> ConfigRecord | None:
        """Return the active config for one product version, or None."""
        key = (normalize_name(data_product_name), int(config_version))
        return self.get_active_configs([key]).get(key)

    def get_active_configs(self, keys: Iterable[tuple[str, int]]) -> Mapping[ConfigKey, ConfigRecord]:
        """Return active configs for many ``(product, version)`` pairs using one query."""
        wanted = {(normalize_name(name), int(version)) for name, version in keys if normalize_name(name)}
        found: dict[ConfigKey, ConfigRecord] = {}
        missing: set[ConfigKey] = set()
        for key in wanted:
            cached = self.cache_get(key, "config")
            if cached is not None:
                found[key] = cached
            else:
                missing.add(key)
        if not missing:
            return found

        names = sorted({name for name, _ in missing})
        sql = (
            f"SELECT {self.select_list} FROM {self._table} "
            f"WHERE {self.column('is_active')} = TRUE "
            f"AND LOWER(TRIM({self.column('data_product_name')})) IN ({placeholders(len(names))})"
        )
        rows = self._connection.fetch_all(sql, names, operation="config.get_active_configs")
        for row in rows:
            record = self._to_record(row)
            key = (normalize_name(record.data_product_name), record.config_version)
            if key in missing and key not in found:
                found[key] = record
                self._cache.set(key, record)
        log_event(
            logging.INFO,
            "config_rows_loaded",
            requested=len(wanted),
            served_from_cache=len(wanted) - len(missing),
            row_count=len(rows),
        )
        return found

    @staticmethod
    def _to_record(row: Mapping[str, Any]) -> ConfigRecord:
        label = f"{row.get('data_product_name')} v{row.get('config_version')}"
        try:
            return ConfigRecord(
                data_product_name=str(row["data_product_name"]).strip(),
                config_version=parse_int(row.get("config_version")),
                display_name=parse_optional_string(row.get("display_name")) or "",
                description=parse_optional_string(row.get("description")) or "",
                snowflake_database=parse_optional_string(row.get("snowflake_database")) or "",
                snowflake_schema=parse_optional_string(row.get("snowflake_schema")) or "",
                snowflake_object=parse_optional_string(row.get("snowflake_object")) or "",
                fields=[
                    ConfigFieldDefinition(
                        name=item["name"],
                        type=item["type"],
                        selectable=item["selectable"],
                        filter_ops=item["filter_ops"],
                        shared_filter=item["shared_filter"],
                    )
                    for item in parse_field_definitions(row.get("fields"))
                ],
                interfaces=parse_interface_names(row.get("interfaces")),
                max_shared_filters=parse_int(row.get("max_shared_filters")),
                max_base_filters=parse_int(row.get("max_base_filters")),
                max_records_per_page=parse_int(row.get("max_records_per_page")),
                bulk_request_max_records=parse_int(row.get("bulk_request_max_records")),
                max_rows_per_file=parse_int(row.get("max_rows_per_file")),
                is_active=parse_bool(row.get("is_active"), default=True),
                last_updated=parse_timestamp(row.get("last_updated")),
                updated_by=parse_optional_string(row.get("updated_by")),
            )
        except (KeyError, ValueError, TypeError, OverflowError) as exc:
            log_event(logging.ERROR, "config_row_invalid", exc_info=True, config=label, error_type=type(exc).__name__)
            raise ConfigurationError(f"Config data is invalid for data product {label}.") from exc
