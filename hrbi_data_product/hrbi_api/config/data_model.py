"""The data model: facts about the configuration tables, read from ``data_model.yaml``.

It holds the version map, the status words, the grant interface names, any renamed database columns and the names of
the fields in the database secret.
``HRBI_DATA_MODEL_FILE`` overrides the file location.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from hrbi_api.common.logging_config import log_event
from hrbi_api.config.settings import ENV_PREFIX
from hrbi_api.config.yaml_file import GENERIC_MESSAGE, read_yaml
from hrbi_api.models.errors import ConfigurationError

DATA_MODEL_FILE_ENV = f"{ENV_PREFIX}DATA_MODEL_FILE"
DEFAULT_DATA_MODEL_FILE = Path(__file__).with_name("data_model.yaml")

_TOP_LEVEL_KEYS = frozenset(
    {"api_versions", "statuses", "grant_interfaces", "bulk_interface", "column_names", "database_secret_fields"}
)
_GRANT_STATUS_KEYS = ("pending", "active", "expired", "revoked")
_SERVICE_ACCOUNT_STATUS_KEYS = ("active", "revoked")
_TABLE_ROLES = ("grant", "config", "service_account")
_VERSION_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_INTERFACE_NAME = re.compile(r"^[a-z][a-z0-9-]*$")
_COLUMN_NAME = re.compile(r"^[a-z_][a-z0-9_]*$")
_SECRET_FIELD_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")

# What the database secret must or may hold. A field not listed in the file is looked up under its own name only.
SECRET_ATTRIBUTES = ("host", "dbname", "user", "password", "port", "sslmode")
DEFAULT_SECRET_FIELDS: Mapping[str, tuple[str, ...]] = {attribute: (attribute,) for attribute in SECRET_ATTRIBUTES}


@dataclass(frozen=True)
class GrantStatuses:
    """The words that mark a grant as pending, active, expired or revoked."""

    pending: str
    active: str
    expired: str
    revoked: str


@dataclass(frozen=True)
class ServiceAccountStatuses:
    """The words that mark a service account as active or revoked."""

    active: str
    revoked: str


@dataclass(frozen=True)
class Statuses:
    """The status vocabulary of both tables."""

    grant: GrantStatuses
    service_account: ServiceAccountStatuses


@dataclass(frozen=True)
class DataModel:
    """Everything ``data_model.yaml`` defines."""

    api_versions: Mapping[str, int]
    statuses: Statuses
    grant_interfaces: tuple[str, ...]
    bulk_interface: str
    column_names: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    secret_fields: Mapping[str, tuple[str, ...]] = field(default_factory=lambda: dict(DEFAULT_SECRET_FIELDS))

    def column_aliases(self, table_role: str) -> Mapping[str, str]:
        """Return the database column names that differ from the code's, for one table role."""
        return self.column_names.get(table_role, {})


class DataModelError(Exception):
    """Internal: the file has problems. All of them are collected so they can be fixed in one pass."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


def matches(value: Any, word: str) -> bool:
    """Return True when a stored status equals ``word``, ignoring case and surrounding spaces."""
    return str(value).strip().upper() == word.strip().upper()


# ------------------------------------------------------------------ validation
def _api_versions(value: Any, problems: list[str]) -> dict[str, int]:
    if not isinstance(value, Mapping) or not value:
        problems.append("api_versions must be a non-empty mapping of URL version to configuration version")
        return {}
    versions: dict[str, int] = {}
    for name, number in value.items():
        key = str(name).strip().lower()
        if not _VERSION_NAME.match(key):
            problems.append(f"api_versions: '{name}' is not a valid version name (for example v1)")
        elif isinstance(number, bool) or not isinstance(number, int) or number < 1:
            problems.append(f"api_versions.{name}: the configuration version must be a whole number of 1 or more")
        elif key in versions:
            problems.append(f"api_versions: '{key}' is listed more than once (names are not case-sensitive)")
        else:
            versions[key] = number
    return versions


def _words(value: Any, label: str, keys: tuple[str, ...], problems: list[str]) -> dict[str, str] | None:
    """Validate one status table: exactly ``keys``, each a distinct word without spaces."""
    if not isinstance(value, Mapping):
        problems.append(f"statuses.{label} must be a mapping with {', '.join(keys)}")
        return None
    before = len(problems)
    unknown = sorted(set(map(str, value)) - set(keys))
    missing = [key for key in keys if key not in value]
    if unknown:
        problems.append(f"statuses.{label}: unknown key(s): {', '.join(unknown)}")
    if missing:
        problems.append(f"statuses.{label}: missing key(s): {', '.join(missing)}")
    words: dict[str, str] = {}
    for key in keys:
        if key not in value:
            continue
        word = value[key]
        if not isinstance(word, str) or not word.strip() or any(ch.isspace() for ch in word.strip()):
            problems.append(f"statuses.{label}.{key}: must be one word, written as it is stored")
        else:
            words[key] = word.strip()
    upper = [w.upper() for w in words.values()]
    if len(set(upper)) != len(upper):
        problems.append(f"statuses.{label}: two statuses use the same word (case is ignored)")
    return words if len(problems) == before else None


def _statuses(value: Any, problems: list[str]) -> Statuses | None:
    if not isinstance(value, Mapping):
        problems.append("statuses must be a mapping with grant and service_account")
        return None
    unknown = sorted(set(map(str, value)) - {"grant", "service_account"})
    if unknown:
        problems.append(f"statuses: unknown key(s): {', '.join(unknown)}")
    grant = _words(value.get("grant"), "grant", _GRANT_STATUS_KEYS, problems)
    account = _words(value.get("service_account"), "service_account", _SERVICE_ACCOUNT_STATUS_KEYS, problems)
    if grant is None or account is None:
        return None
    return Statuses(grant=GrantStatuses(**grant), service_account=ServiceAccountStatuses(**account))


def _interfaces(value: Any, bulk: Any, problems: list[str]) -> tuple[tuple[str, ...], str]:
    names: list[str] = []
    if not isinstance(value, list) or not value:
        problems.append("grant_interfaces must be a non-empty list")
    else:
        for item in value:
            if not isinstance(item, str) or not _INTERFACE_NAME.match(item):
                problems.append(f"grant_interfaces: '{item}' is not a valid interface name")
            elif item in names:
                problems.append(f"grant_interfaces: '{item}' is listed more than once")
            else:
                names.append(item)
    bulk_name = bulk.strip() if isinstance(bulk, str) else ""
    if not bulk_name:
        problems.append("bulk_interface is required")
    elif names and bulk_name not in names:
        problems.append(f"bulk_interface '{bulk_name}' must be one of the grant_interfaces")
    return tuple(names), bulk_name


def _column_names(value: Any, problems: list[str]) -> dict[str, dict[str, str]]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        problems.append("column_names must be a mapping of table (grant, config, service_account) to column names")
        return {}
    result: dict[str, dict[str, str]] = {}
    for table, columns in value.items():
        if table not in _TABLE_ROLES:
            problems.append(f"column_names: unknown table '{table}' (use {', '.join(_TABLE_ROLES)})")
        elif columns is None:
            result[table] = {}
        elif not isinstance(columns, Mapping):
            problems.append(f"column_names.{table} must be a mapping of the code's name to the database's name")
        else:
            mapped: dict[str, str] = {}
            for code_name, database_name in columns.items():
                if not isinstance(code_name, str) or not _COLUMN_NAME.match(code_name):
                    problems.append(f"column_names.{table}: '{code_name}' is not a valid column name")
                elif not isinstance(database_name, str) or not _COLUMN_NAME.match(database_name):
                    problems.append(f"column_names.{table}.{code_name}: '{database_name}' is not a valid column name")
                else:
                    mapped[code_name] = database_name
            result[table] = mapped
    return result


def _secret_fields(value: Any, problems: list[str]) -> dict[str, tuple[str, ...]]:
    """Validate ``database_secret_fields``: for each secret attribute, the field names it may be stored under."""
    result = dict(DEFAULT_SECRET_FIELDS)
    if value is None:
        return result
    if not isinstance(value, Mapping):
        problems.append(
            f"database_secret_fields must be a mapping of {', '.join(SECRET_ATTRIBUTES)} to a list of names"
        )
        return result
    used: dict[str, str] = {}
    for attribute, names in value.items():
        if attribute not in SECRET_ATTRIBUTES:
            problems.append(f"database_secret_fields: unknown entry '{attribute}' (use {', '.join(SECRET_ATTRIBUTES)})")
        elif not isinstance(names, list) or not names:
            problems.append(f"database_secret_fields.{attribute} must be a non-empty list of field names")
        else:
            valid: list[str] = []
            for name in names:
                if not isinstance(name, str) or not _SECRET_FIELD_NAME.match(name):
                    problems.append(f"database_secret_fields.{attribute}: '{name}' is not a valid field name")
                elif name in valid:
                    problems.append(f"database_secret_fields.{attribute}: '{name}' is listed more than once")
                elif name in used and used[name] != attribute:
                    problems.append(f"database_secret_fields: '{name}' is listed for both {used[name]} and {attribute}")
                else:
                    valid.append(name)
                    used[name] = attribute
            if len(valid) == len(names):
                result[attribute] = tuple(valid)
    return result


def parse_data_model(document: Any) -> DataModel:
    """Validate a parsed document and return the model; raise ``DataModelError`` listing every problem."""
    if not isinstance(document, Mapping):
        raise DataModelError(["the file must contain api_versions, statuses, grant_interfaces and bulk_interface"])
    problems: list[str] = []
    unknown = sorted(set(map(str, document)) - _TOP_LEVEL_KEYS)
    if unknown:
        problems.append(f"unknown top-level key(s): {', '.join(unknown)}")
    versions = _api_versions(document.get("api_versions"), problems)
    statuses = _statuses(document.get("statuses"), problems)
    interfaces, bulk = _interfaces(document.get("grant_interfaces"), document.get("bulk_interface"), problems)
    columns = _column_names(document.get("column_names"), problems)
    secret_fields = _secret_fields(document.get("database_secret_fields"), problems)
    if problems or statuses is None:
        raise DataModelError(problems)
    return DataModel(
        api_versions=versions,
        statuses=statuses,
        grant_interfaces=interfaces,
        bulk_interface=bulk,
        column_names=columns,
        secret_fields=secret_fields,
    )


# ------------------------------------------------------------------ loading
def load_data_model(path: str | os.PathLike[str] | None = None) -> DataModel:
    """Load and validate the file (``HRBI_DATA_MODEL_FILE``, else ``data_model.yaml`` beside this module)."""
    configured = (os.environ.get(DATA_MODEL_FILE_ENV) or "").strip()
    location = Path(path) if path else Path(configured) if configured else DEFAULT_DATA_MODEL_FILE
    document = read_yaml(location, "data_model")
    try:
        model = parse_data_model(document)
    except DataModelError as exc:
        log_event(logging.ERROR, "data_model_invalid", outcome="error", file=str(location), problems=exc.problems)
        raise ConfigurationError(GENERIC_MESSAGE) from exc
    log_event(
        logging.INFO,
        "data_model_loaded",
        file=str(location),
        api_versions=dict(model.api_versions),
        grant_interfaces=list(model.grant_interfaces),
        bulk_interface=model.bulk_interface,
        renamed_columns={table: dict(columns) for table, columns in model.column_names.items() if columns},
        secret_field_names={attribute: list(names) for attribute, names in model.secret_fields.items()},  # names only
    )
    return model


@cache
def get_data_model() -> DataModel:
    """Return the validated data model, loaded once per environment; a failed load is retried."""
    return load_data_model()
