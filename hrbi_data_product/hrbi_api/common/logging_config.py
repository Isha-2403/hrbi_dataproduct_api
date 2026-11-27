"""Structured logging, configured by ``config/logging.yaml``.

Code logs an event name with keyword details::

    log_event(logging.INFO, "endpoint_config_loaded", endpoint_count=len(config.endpoints))

The YAML file decides the level, the line format (JSON or text), the fields shown, the destinations, the level of
single modules and which INFO events are switched off. Every line carries the request id and, once the route is
known, the operation id. ``HRBI_LOG_LEVEL`` overrides the level.
"""

from __future__ import annotations

import contextlib
import inspect
import json
import logging
import sys
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, TextIO

LOGGER_NAME = "hrbi_api"
DEFAULT_LOG_LEVEL = "INFO"
SUPPORTED_LOG_LEVELS = ("INFO", "WARNING", "ERROR", "CRITICAL")
STANDARD_FIELDS = ("timestamp", "level", "logger", "function", "line", "message")
FORMAT_STYLES = ("json", "text")
STREAMS = ("stdout", "stderr")

_LOCK = threading.Lock()
_STANDARD_LOG_RECORD_FIELDS = set(logging.makeLogRecord({}).__dict__) | {"asctime", "message"}
_context: ContextVar[dict[str, Any] | None] = ContextVar("log_context", default=None)
_record_factory_installed = False
_overridden_loggers: set[str] = set()
_our_handlers: list[logging.Handler] = []


@dataclass(frozen=True)
class Destination:
    """Where log lines go: a console stream, and the lowest level written there."""

    name: str = "console"
    stream: str = "stderr"
    level: str = DEFAULT_LOG_LEVEL


@dataclass(frozen=True)
class LoggingSettings:
    """What the logging configuration decides."""

    level: str = DEFAULT_LOG_LEVEL
    style: str = "json"
    fields: tuple[str, ...] = STANDARD_FIELDS
    static_fields: Mapping[str, Any] = field(default_factory=dict)  # added to every line
    destinations: tuple[Destination, ...] = (Destination(),)
    loggers: Mapping[str, str] = field(default_factory=dict)  # logger name -> level, for one module or package
    third_party: Mapping[str, str] = field(default_factory=dict)  # library logger name -> level
    disabled_events: frozenset[str] = frozenset()
    problems: tuple[str, ...] = ()  # what was wrong with the configuration file; reported once logging is set up


class DisabledEventsFilter(logging.Filter):
    """Drop the INFO events named in ``events``. A warning or an error is never dropped."""

    def __init__(self, events: frozenset[str] = frozenset()) -> None:
        super().__init__()
        self.events = events

    def filter(self, record: logging.LogRecord) -> bool:
        """Return False for an INFO event that has been switched off."""
        return record.levelno >= logging.WARNING or record.getMessage() not in self.events


class StructuredFormatter(logging.Formatter):
    """Builds the content of a line: the chosen standard fields, the static fields, then the event's details."""

    def __init__(
        self, fields: tuple[str, ...] = STANDARD_FIELDS, static_fields: Mapping[str, Any] | None = None
    ) -> None:
        super().__init__()
        self._fields = fields if "message" in fields else (*fields, "message")  # the event name is always shown
        self._static = dict(static_fields or {})

    def content(self, record: logging.LogRecord) -> dict[str, Any]:
        """Return the line's fields in order; later sources never overwrite earlier ones."""
        available = {
            "timestamp": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "function": record.funcName,
            "line": record.lineno,
            "message": record.getMessage(),
        }
        content = {name: available[name] for name in self._fields if name in available}
        details = {
            key: value
            for key, value in record.__dict__.items()
            if key not in _STANDARD_LOG_RECORD_FIELDS and not key.startswith("_")
        }
        for source in (self._static, details):
            for key, value in source.items():
                content.setdefault(key, value)
        if record.exc_info:
            content["exception"] = self.formatException(record.exc_info)
        return content


class JsonFormatter(StructuredFormatter):
    """One JSON object per line."""

    def format(self, record: logging.LogRecord) -> str:
        """Return the record as one line of JSON."""
        return json.dumps(self.content(record), default=str)


class TextFormatter(StructuredFormatter):
    """A readable line: the standard fields, then ``key=value`` details."""

    def format(self, record: logging.LogRecord) -> str:
        """Return the record as one line of text, followed by the traceback if there is one."""
        content = self.content(record)
        exception = content.pop("exception", None)
        head = [str(content.pop(name)) for name in self._fields if name in content]
        tail = [
            f"{key}={value if isinstance(value, str) else json.dumps(value, default=str)}"
            for key, value in content.items()
        ]
        line = " ".join([*head, *tail])
        return f"{line}\n{exception}" if exception else line


def _safe_details(details: dict[str, Any]) -> dict[str, Any]:
    """Prefix a detail that would collide with another record field, so logging cannot raise and the event is not lost.

    Two kinds collide: built-in record attributes (``name``, ``message``) and the fields bound for the current request
    (``request_id``, ``operation_id``). A collision makes ``logging`` raise, and ``log_event`` swallows that, so the
    event would silently disappear. The request's own value keeps its name; the detail is written as ``ctx_<name>``.
    """
    reserved = _STANDARD_LOG_RECORD_FIELDS | set(_context.get() or {})
    return {(f"ctx_{key}" if key in reserved else key): value for key, value in details.items()}


def _qualified(name: str) -> str:
    return name if name == LOGGER_NAME or name.startswith(f"{LOGGER_NAME}.") else f"{LOGGER_NAME}.{name}"


def log_event(level: int, event: str, *, exc_info: bool | BaseException = False, **details: Any) -> None:
    """Write a structured event; ``details`` become fields of the line.

    The line names the module, function and line that called this, and the level of that module's logger decides
    whether it is written.
    """
    with contextlib.suppress(Exception):  # logging must never be the reason a request fails
        frame = inspect.currentframe()
        caller = frame.f_back if frame is not None else None
        name = _qualified(str(caller.f_globals.get("__name__", LOGGER_NAME)) if caller else LOGGER_NAME)
        logger = logging.getLogger(name)
        if logger.isEnabledFor(level):
            logger.log(level, event, extra=_safe_details(details), exc_info=exc_info, stacklevel=2)


def resolve_log_level(level_name: str | None) -> tuple[int, bool]:
    """Return ``(level, was_valid)``; an unknown or blank name falls back to INFO."""
    name = (level_name or DEFAULT_LOG_LEVEL).strip().upper()
    if name in SUPPORTED_LOG_LEVELS:
        return getattr(logging, name), True
    return logging.INFO, False


def _install_context_record_factory() -> None:
    """Make every record carry the fields bound for the current request."""
    global _record_factory_installed
    if _record_factory_installed:
        return
    current = logging.getLogRecordFactory()

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = current(*args, **kwargs)
        for key, value in (_context.get() or {}).items():
            if not hasattr(record, key):
                setattr(record, key, value)
        return record

    logging.setLogRecordFactory(factory)
    _record_factory_installed = True


def _stream(name: str) -> TextIO:
    return sys.stdout if name == "stdout" else sys.stderr


def _build_handlers(settings: LoggingSettings) -> list[logging.Handler]:
    """One handler per configured destination, all sharing the format and the switched-off events."""
    formatter_class = TextFormatter if settings.style == "text" else JsonFormatter
    events_filter = DisabledEventsFilter(settings.disabled_events)
    handlers: list[logging.Handler] = []
    for destination in settings.destinations:
        handler = logging.StreamHandler(_stream(destination.stream))
        handler.setLevel(resolve_log_level(destination.level)[0])
        handler.setFormatter(formatter_class(settings.fields, settings.static_fields))
        handler.addFilter(events_filter)
        handlers.append(handler)
    return handlers


def _apply_levels(loggers: Mapping[str, str], third_party: Mapping[str, str]) -> None:
    """Set the level of each named logger, and clear the ones an earlier configuration set but this one does not."""
    wanted = {**third_party, **loggers}
    for name in _overridden_loggers - set(wanted):
        logging.getLogger(name).setLevel(logging.NOTSET)
    for name, level_name in wanted.items():
        logging.getLogger(name).setLevel(resolve_log_level(level_name)[0])
    _overridden_loggers.clear()
    _overridden_loggers.update(wanted)


def configure_logging(settings: LoggingSettings | str | None = None) -> logging.Logger:
    """Apply the settings to the package logger (replacing what an earlier call set up) and return it.

    ``settings`` may also be just a level name. An unsupported level falls back to INFO with a warning, and a
    problem in the configuration file is reported once, so a logging mistake never fails a request.
    """
    if not isinstance(settings, LoggingSettings):
        settings = LoggingSettings(level=settings or DEFAULT_LOG_LEVEL)
    level, valid = resolve_log_level(settings.level)
    with _LOCK:
        logger = logging.getLogger(LOGGER_NAME)
        for handler in _our_handlers:
            logger.removeHandler(handler)
        _our_handlers[:] = _build_handlers(settings)
        for handler in _our_handlers:
            logger.addHandler(handler)
        _install_context_record_factory()
        logger.setLevel(level)
        logger.propagate = False
        _apply_levels(settings.loggers, settings.third_party)
    if not valid:
        logger.warning(
            "invalid_log_level_configured", extra={"configured_value": str(settings.level), "applied_level": "INFO"}
        )
    if settings.problems:
        logger.warning("logging_config_invalid", extra={"problems": list(settings.problems)})
    return logger


def our_handlers() -> list[logging.Handler]:
    """The handlers built from the configuration (tests and tooling use this to redirect the output)."""
    return list(_our_handlers)


@contextmanager
def bind_context(**fields: Any) -> Iterator[None]:
    """Add fields to every record written inside the block."""
    token = _context.set({**(_context.get() or {}), **fields})
    try:
        yield
    finally:
        _context.reset(token)


def set_context(**fields: Any) -> None:
    """Add fields to every record written until the current request scope ends (for example ``operation_id``)."""
    _context.set({**(_context.get() or {}), **fields})


@contextmanager
def request_scope(request_id: str) -> Iterator[None]:
    """Tag every record written inside the block with ``request_id``; fields set inside end with the block."""
    token = _context.set({**(_context.get() or {}), "request_id": request_id})
    try:
        yield
    finally:
        _context.reset(token)
