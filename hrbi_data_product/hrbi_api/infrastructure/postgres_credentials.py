"""Parse the database secret from AWS Secrets Manager.

The secret holds host, port, dbname, user, password and sslmode. ``port`` defaults to 5432, ``sslmode`` to ``require``.
The names those fields go by in the secret are listed in ``data_model.yaml`` (``database_secret_fields``).
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from hrbi_api.common.logging_config import log_event
from hrbi_api.config.data_model import get_data_model
from hrbi_api.models.errors import ConfigurationError

SSL_MODES = ("disable", "require", "verify-full")
DEFAULT_PORT = 5432
DEFAULT_SSL_MODE = "require"

_HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")

_REQUIRED = ("host", "dbname", "user", "password")  # port and sslmode are optional


@dataclass(frozen=True)
class PostgresCredentials:
    """Where and as whom the API connects. ``repr`` hides the password."""

    host: str
    port: int
    dbname: str
    user: str
    password: str = field(repr=False)
    sslmode: str = DEFAULT_SSL_MODE


def _invalid(problems: list[str]) -> ConfigurationError:
    # Field names go to the log; the caller only ever sees a generic message.
    log_event(logging.ERROR, "database_secret_invalid", outcome="error", problems=problems)
    return ConfigurationError("The database credentials are invalid.")


def _first(document: dict[str, Any], names: Sequence[str]) -> Any:
    """Return the value of the first of ``names`` that is present and not empty, else None."""
    return next((document[name] for name in names if document.get(name)), None)


def _port(document: dict[str, Any], names: Sequence[str], problems: list[str]) -> int:
    raw = _first(document, names)
    if raw in (None, ""):
        return DEFAULT_PORT
    try:
        port = int(str(raw).strip())
    except ValueError:
        problems.append("port must be a number")
        return DEFAULT_PORT
    if not 1 <= port <= 65535:
        problems.append("port must be between 1 and 65535")
    return port


def parse_credentials(secret: str, fields: Mapping[str, Sequence[str]] | None = None) -> PostgresCredentials:
    """Validate the secret's JSON and return typed credentials, or raise ``ConfigurationError``.

    ``fields`` maps each attribute to the names it may be stored under; by default they come from ``data_model.yaml``.
    Every problem is collected and logged together (field names only, never values).
    """
    names_for = get_data_model().secret_fields if fields is None else fields
    try:
        document: Any = json.loads(secret)
    except (json.JSONDecodeError, TypeError) as exc:
        raise _invalid(["secret is not valid JSON"]) from exc
    if not isinstance(document, dict):
        raise _invalid(["secret must be a JSON object"])

    problems: list[str] = []
    values: dict[str, str] = {}
    for attribute in _REQUIRED:
        names = names_for[attribute]
        raw = _first(document, names)
        if not isinstance(raw, str) or not raw.strip():
            problems.append(f"missing or empty field: {names[0]}")
            continue
        values[attribute] = raw if attribute == "password" else raw.strip()

    if "host" in values and not _HOST.match(values["host"]):
        problems.append("host is not a valid host name or address")
    for attribute in ("dbname", "user"):
        if attribute in values and len(values[attribute].encode("utf-8")) > 63:
            problems.append(f"{attribute} is longer than 63 bytes")
    port = _port(document, names_for["port"], problems)
    sslmode = str(_first(document, names_for["sslmode"]) or DEFAULT_SSL_MODE).strip().lower()
    if sslmode not in SSL_MODES:
        problems.append(f"sslmode must be one of {', '.join(SSL_MODES)}")
    if problems:
        raise _invalid(problems)

    return PostgresCredentials(
        host=values["host"],
        port=port,
        dbname=values["dbname"],
        user=values["user"],
        password=values["password"],
        sslmode=sslmode,
    )
