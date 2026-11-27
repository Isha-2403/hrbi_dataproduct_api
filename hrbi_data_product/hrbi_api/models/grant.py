"""Typed access-grant record (table ``hrbi_access_grant``)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True)
class GrantRecord:
    """An approved access request: what a consumer may read and which identity runs it."""

    grant_id: str
    consumer_account: str
    data_product_name: str
    config_version: int
    api_version: str
    interfaces: list[str] = field(default_factory=list)
    bulk_formats: list[str] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    base_filters: list[dict] = field(default_factory=list)
    service_account: str | None = None
    status: str = ""  # the repository fills it from the table; blank never matches a real status
    snowflake_role: str | None = None
    approval_ref: str | None = None
    contract_version: str | None = None
    effective_from: datetime | None = None
    approved_by: str | None = None
    approved_at: datetime | None = None
    last_updated: datetime | None = None
    updated_by: str | None = None
