"""Shared plumbing for the database-backed repositories."""

from __future__ import annotations

import logging
import re
from collections.abc import Hashable, Mapping, Sequence
from typing import Any

from hrbi_api.common.logging_config import log_event
from hrbi_api.common.ttl_cache import TtlCache
from hrbi_api.config.data_model import get_data_model
from hrbi_api.models.errors import ConfigurationError
from hrbi_api.repositories.interfaces import QueryRunner

_TABLE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*(\.[A-Za-z_][A-Za-z0-9_$]*){0,2}$")
_COLUMN_NAME = re.compile(r"^[a-z_][a-z0-9_]*$")


def placeholders(count: int) -> str:
    """Return ``?, ?, ?`` for ``count`` bound values (used to build IN lists safely)."""
    if count < 1:
        raise ValueError("at least one placeholder is required")
    return ", ".join("?" for _ in range(count))


class SqlRepository:
    """Base class for the repositories: the connection, a validated table name and a TTL cache.

    Table and column names come only from validated settings and ``data_model.yaml``; request values are always bound as
    ``?`` parameters. ``column(name)`` returns the database's name for a column the code calls ``name``.
    """

    columns: Sequence[str] = ()
    table_role: str = ""

    def __init__(
        self,
        connection: QueryRunner,
        table: str,
        cache_ttl_seconds: int,
        column_aliases: Mapping[str, str] | None = None,
    ) -> None:
        if not _TABLE_NAME.match(table):
            raise ConfigurationError("The service configuration is invalid.")
        aliases = dict(get_data_model().column_aliases(self.table_role) if column_aliases is None else column_aliases)
        unknown = sorted(set(aliases) - set(self.columns))
        if unknown:
            log_event(logging.ERROR, "column_alias_for_unknown_column", table_role=self.table_role, columns=unknown)
            raise ConfigurationError("The service configuration is invalid.")
        for column in (*self.columns, *aliases.values()):
            if not _COLUMN_NAME.match(column):  # guards against a bad edit to a constant or to the data model file
                raise ConfigurationError("The service configuration is invalid.")
        self._connection = connection
        self._table = table
        self._aliases = aliases
        self._cache: TtlCache = TtlCache(cache_ttl_seconds)
        log_event(
            logging.INFO,
            "repository_ready",
            repository=type(self).__name__,
            table=table,
            cache_ttl_seconds=cache_ttl_seconds,
            renamed_columns=aliases,
        )

    def column(self, name: str) -> str:
        """Return the database's name for a column the code calls ``name``."""
        return self._aliases.get(name, name)

    @property
    def select_list(self) -> str:
        """Return the explicit column list (never ``SELECT *``)."""
        parts = []
        for column in self.columns:
            real = self._aliases.get(column)
            parts.append(f"{real} AS {column}" if real else column)
        return ", ".join(parts)

    def cache_get(self, key: Hashable, kind: str) -> Any | None:
        """Read the cache and log whether it was a hit or a miss, so a stale answer can be explained."""
        value = self._cache.get(key)
        log_event(
            logging.INFO,
            "cache_hit" if value is not None else "cache_miss",
            repository=type(self).__name__,
            kind=kind,
            cache_enabled=self._cache.enabled,
        )
        return value

    def clear_cache(self) -> None:
        """Drop cached rows (used by tests and manual refresh tooling)."""
        self._cache.clear()
