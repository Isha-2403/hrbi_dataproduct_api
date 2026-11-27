"""Settings for the catalog endpoints, read from environment variables when a data-product endpoint is first called.

The database connection details live in AWS Secrets Manager; only the secret's id (``HRBI_DATABASE_SECRET_ID``,
required) and non-sensitive tuning values are configured here.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from hrbi_api.common.logging_config import log_event
from hrbi_api.config.settings import ENV_PREFIX
from hrbi_api.models.errors import ConfigurationError

MAX_CACHE_TTL_SECONDS = 60  # a revoked grant must stop being served within 60 seconds

# Tuning defaults, each written once and overridable by environment variable.
DEFAULT_TIMEOUT_SECONDS = 5  # connecting and every network read
DEFAULT_STATEMENT_TIMEOUT_SECONDS = 4  # the database cancels a slower query itself; must stay below the timeout above
DEFAULT_APPLICATION_NAME = "hrbi-data-product-api"  # shown in the database's own session list (pg_stat_activity)

_TABLE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*(\.[A-Za-z_][A-Za-z0-9_$]*){0,2}$")
_APPLICATION_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")  # PostgreSQL keeps at most 63 bytes


@dataclass(frozen=True)
class TableSettings:
    """Names of the metadata tables the catalog reads."""

    config_table: str = "hrbi_config_store"
    grant_table: str = "hrbi_access_grant"
    service_account_table: str = "hrbi_service_account"


@dataclass(frozen=True)
class DatabaseSettings:
    """Where to find the database secret, and connection tuning.

    ``timeout_seconds`` bounds connecting and every network read. ``statement_timeout_seconds`` is enforced by the
    server and is kept below it, so a slow query is cancelled by the database before the socket gives up.
    """

    secret_id: str
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS
    statement_timeout_seconds: int = DEFAULT_STATEMENT_TIMEOUT_SECONDS
    application_name: str = DEFAULT_APPLICATION_NAME


@dataclass(frozen=True)
class CatalogSettings:
    """All settings of the catalog endpoints."""

    database: DatabaseSettings
    tables: TableSettings = field(default_factory=TableSettings)
    cache_ttl_seconds: int = MAX_CACHE_TTL_SECONDS


class SettingsValidationError(Exception):
    """Internal: collects every validation problem so they are fixed in one pass."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


def _bounded_int(
    env: Mapping[str, str], name: str, default: int, minimum: int, maximum: int, problems: list[str]
) -> int:
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        problems.append(f"{name} must be an integer")
        return default
    if not minimum <= value <= maximum:
        problems.append(f"{name} must be between {minimum} and {maximum}")
        return default
    return value


def _required(env: Mapping[str, str], name: str, problems: list[str]) -> str:
    value = (env.get(name) or "").strip()
    if not value:
        problems.append(f"{name} is required")
    return value


def _application_name(env: Mapping[str, str], name: str, problems: list[str]) -> str:
    value = (env.get(name) or "").strip() or DEFAULT_APPLICATION_NAME
    if not _APPLICATION_NAME.match(value):
        problems.append(f"{name} must be 1 to 63 letters, digits, '.', '_' or '-', starting with a letter or digit")
        return DEFAULT_APPLICATION_NAME
    return value


def _table(env: Mapping[str, str], name: str, default: str, problems: list[str]) -> str:
    value = (env.get(name) or "").strip() or default
    if not _TABLE_NAME.match(value):
        problems.append(f"{name} must be a table name, optionally schema-qualified (schema.table)")
        return default
    return value


def build_catalog_settings(env: Mapping[str, str]) -> CatalogSettings:
    """Build validated settings from a mapping; raise ``SettingsValidationError`` listing every problem."""
    problems: list[str] = []
    timeout = _bounded_int(env, f"{ENV_PREFIX}DATABASE_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS, 1, 60, problems)
    statement_timeout = _bounded_int(
        env, f"{ENV_PREFIX}DATABASE_STATEMENT_TIMEOUT_SECONDS", DEFAULT_STATEMENT_TIMEOUT_SECONDS, 1, 60, problems
    )
    if statement_timeout >= timeout and not problems:
        problems.append(
            f"{ENV_PREFIX}DATABASE_STATEMENT_TIMEOUT_SECONDS must be smaller than {ENV_PREFIX}DATABASE_TIMEOUT_SECONDS"
        )
    database = DatabaseSettings(
        secret_id=_required(env, f"{ENV_PREFIX}DATABASE_SECRET_ID", problems),
        timeout_seconds=timeout,
        statement_timeout_seconds=statement_timeout,
        application_name=_application_name(env, f"{ENV_PREFIX}DATABASE_APPLICATION_NAME", problems),
    )
    defaults = TableSettings()
    tables = TableSettings(
        config_table=_table(env, f"{ENV_PREFIX}CONFIG_TABLE", defaults.config_table, problems),
        grant_table=_table(env, f"{ENV_PREFIX}GRANT_TABLE", defaults.grant_table, problems),
        service_account_table=_table(
            env, f"{ENV_PREFIX}SERVICE_ACCOUNT_TABLE", defaults.service_account_table, problems
        ),
    )
    cache_ttl = _bounded_int(
        env, f"{ENV_PREFIX}CACHE_TTL_SECONDS", MAX_CACHE_TTL_SECONDS, 0, MAX_CACHE_TTL_SECONDS, problems
    )
    if problems:
        raise SettingsValidationError(problems)
    return CatalogSettings(database=database, tables=tables, cache_ttl_seconds=cache_ttl)


def load_catalog_settings(env: Mapping[str, str] | None = None) -> CatalogSettings:
    """Load and validate the catalog settings from the environment.

    Problems are logged in full but surfaced to API callers only as a generic ``configuration_error``, so
    variable names are not leaked.
    """
    try:
        settings = build_catalog_settings(os.environ if env is None else env)
    except SettingsValidationError as exc:
        log_event(logging.ERROR, "catalog_settings_invalid", outcome="error", problems=exc.problems)
        raise ConfigurationError("The service configuration is invalid.") from exc
    log_event(
        logging.INFO,
        "catalog_settings_loaded",
        secret_id=settings.database.secret_id,  # the secret's name, never its contents
        grant_table=settings.tables.grant_table,
        config_table=settings.tables.config_table,
        service_account_table=settings.tables.service_account_table,
        database_timeout_seconds=settings.database.timeout_seconds,
        statement_timeout_seconds=settings.database.statement_timeout_seconds,
        application_name=settings.database.application_name,
        cache_ttl_seconds=settings.cache_ttl_seconds,
    )
    return settings
