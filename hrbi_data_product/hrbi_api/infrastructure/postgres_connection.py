"""PostgreSQL access through ``pg8000``: login with the secret, session reuse, reconnect and error mapping."""

from __future__ import annotations

import contextlib
import logging
import ssl
import threading
import time
from collections.abc import Callable, Sequence
from typing import Any

import pg8000.dbapi
from pg8000.exceptions import DatabaseError, Error, InterfaceError

from hrbi_api.common.logging_config import log_event
from hrbi_api.common.singleton import SingletonMeta
from hrbi_api.config.catalog_settings import DatabaseSettings
from hrbi_api.infrastructure.postgres_credentials import PostgresCredentials, parse_credentials
from hrbi_api.infrastructure.secrets_provider import SecretsProvider
from hrbi_api.models.errors import ApiError, InternalError, UpstreamUnavailableError

# SQLSTATE codes (PostgreSQL Appendix A).
_AUTH_FAILURE = frozenset(
    {"28P01", "28000"}
)  # invalid password / invalid authorization (for example a rotated password)
_STATEMENT_TIMEOUT = "57014"  # query_canceled: the server enforced statement_timeout
_SESSION_GONE = frozenset({"57P01", "57P02", "57P03"})  # the server shut the session down

# What the caller is told; the log holds the detail.
_MESSAGE_QUERY_FAILED = "A database query could not be completed."
_MESSAGE_UNAVAILABLE = "The database is temporarily unavailable."
_MESSAGE_TOO_SLOW = "The database took too long to respond."


def _sqlstate(exc: BaseException) -> str | None:
    """Return the SQLSTATE of a server-side error, or None."""
    if isinstance(exc, DatabaseError) and exc.args and isinstance(exc.args[0], dict):
        code = exc.args[0].get("C")
        return str(code) if code else None
    return None


def _ssl_context(sslmode: str) -> ssl.SSLContext | None:
    """``disable``: no TLS. ``require``: TLS without checking the certificate. ``verify-full``: TLS and verify."""
    if sslmode == "disable":
        return None
    if sslmode == "verify-full":
        return ssl.create_default_context()
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def to_format_style(sql: str, parameter_count: int) -> str:
    """Convert portable ``?`` placeholders to the driver's ``%s`` style.

    The repositories build their SQL from constants and validated names, with no literal ``?`` or ``%``, so a plain
    replacement is exact. Anything else is a programming error and is refused rather than guessed at.
    """
    if "%" in sql or sql.count("?") != parameter_count:
        raise InternalError(_MESSAGE_QUERY_FAILED)
    return sql.replace("?", "%s")


class PostgresConnectionManager(metaclass=SingletonMeta):
    """Own the single warm, read-only database session of this Lambda environment.

    The session is created on first use and reused. A dead session is replaced and the statement retried once; a
    rejected login re-reads the secret and retries once. Driver errors are logged and returned as safe ``ApiError``s.
    """

    def __init__(
        self, settings: DatabaseSettings, secrets: SecretsProvider, connector: Callable[..., Any] | None = None
    ) -> None:
        self._settings = settings
        self._secrets = secrets
        self._connect = connector or pg8000.dbapi.connect
        self._connection: Any | None = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ public API
    def fetch_all(self, sql: str, params: Sequence[Any] = (), *, operation: str) -> list[dict[str, Any]]:
        """Run a read-only statement and return rows as dicts with lower-case keys.

        ``params`` are bound positionally to ``?`` placeholders; values are never interpolated into the SQL text.
        ``operation`` labels the log entry.
        """
        try:
            statement = to_format_style(sql, len(params))
        except InternalError:
            log_event(logging.ERROR, "database_statement_invalid", operation=operation, parameter_count=len(params))
            raise
        with self._lock:
            for attempt in (1, 2):
                started = time.perf_counter()
                session_reused = self._connection is not None
                log_event(
                    logging.INFO,
                    "database_query_started",
                    operation=operation,
                    attempt=attempt,
                    session_reused=session_reused,
                    parameter_count=len(params),
                )
                try:
                    connection = self._ensure_connection()
                    rows = self._execute(connection, statement, params)
                except ApiError:
                    raise
                except (Error, OSError) as exc:
                    if attempt == 1 and self._is_dead_session(exc):
                        log_event(
                            logging.WARNING,
                            "database_session_reset",
                            operation=operation,
                            error_type=type(exc).__name__,
                            sqlstate=_sqlstate(exc),
                        )
                        self._discard_connection()
                        continue
                    self._log_failure(operation, exc, started)
                    if self._is_dead_session(exc):
                        self._discard_connection()
                    raise self._translate(exc) from exc
                except Exception as exc:  # not a driver error: the state of the session is unknown, so drop it
                    self._log_failure(operation, exc, started)
                    self._discard_connection()
                    raise InternalError(_MESSAGE_QUERY_FAILED) from exc
                log_event(
                    logging.INFO,
                    "database_query_completed",
                    operation=operation,
                    row_count=len(rows),
                    session_reused=session_reused,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                )
                return rows
        raise InternalError  # pragma: no cover - the loop always returns or raises

    def close(self) -> None:
        """Close the session (used by tests and local tooling)."""
        with self._lock:
            self._discard_connection()

    # ------------------------------------------------------------- connection management
    def _ensure_connection(self) -> Any:
        if self._connection is None:
            self._connection = self._open_connection()
        return self._connection

    def _open_connection(self) -> Any:
        started = time.perf_counter()
        for refresh_secret in (False, True):
            secret = self._secrets.get_secret_string(self._settings.secret_id, force_refresh=refresh_secret)
            credentials = parse_credentials(secret)
            connection = None
            log_event(
                logging.INFO,
                "database_connecting",
                host=credentials.host,
                port=credentials.port,
                database=credentials.dbname,
                user=credentials.user,
                timeout_seconds=self._settings.timeout_seconds,
            )
            try:
                connection = self._connect(**self._connect_kwargs(credentials))
                self._configure_session(connection)
            except (Error, OSError) as exc:
                if connection is not None:
                    with contextlib.suppress(Exception):
                        connection.close()
                if not refresh_secret and _sqlstate(exc) in _AUTH_FAILURE:
                    log_event(logging.WARNING, "database_login_failed_refreshing_secret", sqlstate=_sqlstate(exc))
                    continue
                self._log_failure("connect", exc, started)
                raise self._translate(exc) from exc
            except Exception as exc:  # not a driver error: close what was opened and report it safely
                if connection is not None:
                    with contextlib.suppress(Exception):
                        connection.close()
                self._log_failure("connect", exc, started)
                raise InternalError(_MESSAGE_QUERY_FAILED) from exc
            log_event(
                logging.INFO,
                "database_connected",
                outcome="success",
                host=credentials.host,
                database=credentials.dbname,
                user=credentials.user,
                sslmode=credentials.sslmode,
                latency_ms=int((time.perf_counter() - started) * 1000),
            )
            return connection
        raise InternalError  # pragma: no cover - the loop returns or raises

    def _connect_kwargs(self, credentials: PostgresCredentials) -> dict[str, Any]:
        return {
            "host": credentials.host,
            "port": credentials.port,
            "database": credentials.dbname,
            "user": credentials.user,
            "password": credentials.password,
            "ssl_context": _ssl_context(credentials.sslmode),
            "timeout": self._settings.timeout_seconds,
            "application_name": self._settings.application_name,
        }

    def _configure_session(self, connection: Any) -> None:
        """No open transaction between requests, a server-side statement timeout, and no writes."""
        connection.autocommit = True
        cursor = connection.cursor()
        try:
            cursor.execute(f"SET statement_timeout = {int(self._settings.statement_timeout_seconds) * 1000}")
            cursor.execute("SET default_transaction_read_only = on")
        finally:
            cursor.close()

    def _discard_connection(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            with contextlib.suppress(Exception):  # a broken session must never mask the real error
                connection.close()

    # ------------------------------------------------------------------ execution
    @staticmethod
    def _execute(connection: Any, statement: str, params: Sequence[Any]) -> list[dict[str, Any]]:
        cursor = connection.cursor()
        try:
            cursor.execute(statement, list(params))
            if cursor.description is None:
                return []
            columns = [str(description[0]).lower() for description in cursor.description]
            return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]
        finally:
            cursor.close()

    # ------------------------------------------------------------- error handling
    @staticmethod
    def _is_dead_session(exc: BaseException) -> bool:
        """Return True when the session cannot be reused: a network failure, closed connection or server shutdown."""
        return isinstance(exc, (InterfaceError, OSError)) or _sqlstate(exc) in _SESSION_GONE

    @staticmethod
    def _translate(exc: BaseException) -> ApiError:
        """Map a driver error to a safe API error: 503 for availability, 500 for our own faults."""
        code = _sqlstate(exc)
        if code == _STATEMENT_TIMEOUT:
            return UpstreamUnavailableError(_MESSAGE_TOO_SLOW)
        if code is None or code in _AUTH_FAILURE or code in _SESSION_GONE or code.startswith(("08", "28", "53")):
            return UpstreamUnavailableError(_MESSAGE_UNAVAILABLE)
        return InternalError(_MESSAGE_QUERY_FAILED)

    @staticmethod
    def _log_failure(operation: str, exc: BaseException, started: float) -> None:
        details = exc.args[0] if exc.args and isinstance(exc.args[0], dict) else {}
        log_event(
            logging.ERROR,
            "database_query_failed",
            exc_info=exc,
            operation=operation,
            outcome="error",
            error_type=type(exc).__name__,
            sqlstate=_sqlstate(exc),
            database_message=details.get("M"),
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
