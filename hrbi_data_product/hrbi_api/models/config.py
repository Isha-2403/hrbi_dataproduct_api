"""Typed product configuration records (table ``hrbi_config_store``)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True)
class ConfigFieldDefinition:
    """A product field and the operations allowed on it."""

    name: str
    type: str = "unknown"
    selectable: bool = True
    filter_ops: list[str] = field(default_factory=list)
    shared_filter: bool = False


@dataclass(frozen=True)
class ConfigRecord:
    """One row of the Config Store: product metadata, interfaces, and limits."""

    data_product_name: str
    config_version: int
    display_name: str
    description: str
    snowflake_database: str
    snowflake_schema: str
    snowflake_object: str
    fields: list[ConfigFieldDefinition] = field(default_factory=list)
    interfaces: list[str] = field(default_factory=list)
    max_shared_filters: int = 0
    max_base_filters: int = 0
    max_records_per_page: int = 0
    bulk_request_max_records: int = 0
    max_rows_per_file: int = 0
    is_active: bool = True
    last_updated: datetime | None = None
    updated_by: str | None = None
