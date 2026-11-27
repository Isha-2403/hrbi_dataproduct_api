"""Result objects for catalog listing, authorization, and the public schema response."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class SchemaColumn:
    """One approved product column in the schema response."""

    name: str
    type: str


@dataclass(frozen=True)
class SharedFilter:
    """One shared filter field and its allowed operators."""

    field: str
    operators: list[str]


@dataclass(frozen=True)
class DataProductSchemaResponse:
    """The schema response."""

    data_product: str
    api_version: str
    config_version: int
    columns: list[SchemaColumn]
    shared_filters: list[SharedFilter]
    base_filters: list[dict[str, object]]
    interfaces: list[str]
    bulk_formats: list[str]
    max_records_per_page: int


@dataclass(frozen=True)
class AccessibleProductContext:
    """A product version a consumer can reach through the catalog."""

    data_product_name: str
    api_version: str
    config_version: int
    display_name: str
    description: str
    interfaces: list[str] = field(default_factory=list)
