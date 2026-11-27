"""Validated entitlement details returned for an authorized request."""

from __future__ import annotations

from dataclasses import dataclass, field

from hrbi_api.models.config import ConfigRecord


@dataclass(frozen=True)
class EntitlementContext:
    """The approved grant details used to serve one consumer request."""

    grant_id: str
    consumer_account: str
    data_product_name: str
    config_version: int
    api_version: str
    requested_interface: str
    approved_columns: list[str] = field(default_factory=list)
    base_filters: list[dict] = field(default_factory=list)
    approved_interfaces: list[str] = field(default_factory=list)
    bulk_formats: list[str] = field(default_factory=list)
    service_account_name: str | None = None
    snowflake_role: str | None = None


@dataclass(frozen=True)
class Authorization:
    """The validated grant details together with the product configuration they apply to."""

    entitlement: EntitlementContext
    config: ConfigRecord
