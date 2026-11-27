"""Typed service-account status record (table ``hrbi_service_account``)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class ServiceAccountRecord:
    """A service account's status and audit metadata."""

    service_account_name: str
    status: str
    last_updated: datetime | None = None
    updated_by: str | None = None
