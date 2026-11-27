"""Read ``logging.yaml``: the level, line format, fields, destinations, per-module levels and switched-off events.

Logging must never stop a request, so this loader never raises. A missing or invalid file gives safe defaults and the
problems are reported once logging is set up. ``HRBI_LOG_LEVEL``, when set, replaces the file's ``level``;
``HRBI_LOGGING_FILE`` names another copy of the file.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from hrbi_api.common.logging_config import (
    DEFAULT_LOG_LEVEL,
    FORMAT_STYLES,
    LOGGER_NAME,
    STANDARD_FIELDS,
    STREAMS,
    SUPPORTED_LOG_LEVELS,
    Destination,
    LoggingSettings,
)
from hrbi_api.config.settings import ENV_PREFIX

LOGGING_FILE_ENV = f"{ENV_PREFIX}LOGGING_FILE"
LOG_LEVEL_ENV = f"{ENV_PREFIX}LOG_LEVEL"
DEFAULT_LOGGING_FILE = Path(__file__).with_name("logging.yaml")

_SECTION_KEYS = frozenset({"level", "format", "destinations", "loggers", "third_party", "disabled_events"})
_FORMAT_KEYS = frozenset({"style", "fields", "static_fields"})
_DESTINATION_KEYS = frozenset({"name", "type", "stream", "level"})
_RESERVED_STATIC = frozenset({*STANDARD_FIELDS, "request_id", "operation_id", "exception"})
_LOGGER_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")
_EVENT_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
_FIELD_NAME = re.compile(r"^[a-z][a-z0-9_]*$")


def _level(value: Any, where: str, problems: list[str]) -> str | None:
    """Return the level name in upper case, or None (and a problem) when it is not a supported level."""
    name = str(value).strip().upper() if isinstance(value, str) else ""
    if name in SUPPORTED_LOG_LEVELS:
        return name
    problems.append(f"{where}: '{value}' is not a supported level (use {', '.join(SUPPORTED_LOG_LEVELS)})")
    return None


def _levels(value: Any, key: str, own_package: bool, problems: list[str]) -> dict[str, str]:
    """Validate a mapping of logger name -> level. ``own_package`` requires (True) or forbids (False) our package."""
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        problems.append(f"{key} must be a mapping of logger name to level")
        return {}
    levels: dict[str, str] = {}
    for name, level_name in value.items():
        in_package = isinstance(name, str) and (name == LOGGER_NAME or name.startswith(f"{LOGGER_NAME}."))
        if not isinstance(name, str) or not _LOGGER_NAME.match(name):
            problems.append(f"{key}: '{name}' is not a valid logger name")
        elif own_package and not in_package:
            problems.append(f"{key}: '{name}' must start with {LOGGER_NAME}")
        elif not own_package and in_package:
            problems.append(f"{key}: '{name}' belongs under loggers, not {key}")
        elif (level := _level(level_name, f"{key}.{name}", problems)) is not None:
            levels[name] = level
    return levels


def _events(value: Any, problems: list[str]) -> frozenset[str]:
    """Validate ``disabled_events``: a list of event names."""
    if value is None:
        return frozenset()
    if not isinstance(value, list):
        problems.append("disabled_events must be a list of event names")
        return frozenset()
    events: set[str] = set()
    for item in value:
        if isinstance(item, str) and _EVENT_NAME.match(item):
            events.add(item)
        else:
            problems.append(f"disabled_events: '{item}' is not a valid event name")
    return frozenset(events)


def _format(value: Any, problems: list[str]) -> tuple[str, tuple[str, ...], dict[str, Any]]:
    """Validate ``format``; return the style, the standard fields to show and the static fields."""
    style, fields = "json", STANDARD_FIELDS
    static: dict[str, Any] = {}
    if value is None:
        return style, fields, static
    if not isinstance(value, Mapping):
        problems.append("format must be a mapping with style, fields and static_fields")
        return style, fields, static
    unknown = sorted(set(map(str, value)) - _FORMAT_KEYS)
    if unknown:
        problems.append(f"format: unknown key(s): {', '.join(unknown)}")
    if "style" in value:
        if value["style"] in FORMAT_STYLES:
            style = value["style"]
        else:
            problems.append(f"format.style: '{value['style']}' is not supported (use {', '.join(FORMAT_STYLES)})")
    if "fields" in value:
        wanted = value["fields"]
        if (
            isinstance(wanted, list)
            and wanted
            and all(item in STANDARD_FIELDS for item in wanted)
            and len(set(wanted)) == len(wanted)
        ):
            fields = tuple(wanted)
        else:
            problems.append(f"format.fields must be a list of distinct names from: {', '.join(STANDARD_FIELDS)}")
    if "static_fields" in value:
        static = _static_fields(value["static_fields"], problems)
    return style, fields, static


def _static_fields(value: Any, problems: list[str]) -> dict[str, Any]:
    """Validate ``format.static_fields``: names and plain values added to every line."""
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        problems.append("format.static_fields must be a mapping of field name to value")
        return {}
    static: dict[str, Any] = {}
    for name, item in value.items():
        if not isinstance(name, str) or not _FIELD_NAME.match(name) or name in _RESERVED_STATIC:
            problems.append(f"format.static_fields: '{name}' is not a usable field name")
        elif not isinstance(item, (str, int, float, bool)):
            problems.append(f"format.static_fields.{name}: the value must be text, a number or true/false")
        else:
            static[name] = item
    return static


def _destinations(value: Any, problems: list[str]) -> tuple[Destination, ...]:
    """Validate ``destinations``; an invalid or missing list means one console destination."""
    default = (Destination(),)
    if value is None:
        return default
    if not isinstance(value, list) or not value:
        problems.append("destinations must be a non-empty list")
        return default
    result: list[Destination] = []
    for index, item in enumerate(value, start=1):
        label = f"destinations #{index}"
        if not isinstance(item, Mapping):
            problems.append(f"{label}: must be a mapping")
            continue
        unknown = sorted(set(map(str, item)) - _DESTINATION_KEYS)
        if unknown:
            problems.append(f"{label}: unknown key(s): {', '.join(unknown)}")
        name = item.get("name")
        before = len(problems)
        if not isinstance(name, str) or not _FIELD_NAME.match(name):
            problems.append(f"{label}: name is required (lower-case letters, digits, _)")
        elif any(d.name == name for d in result):
            problems.append(f"{label}: name '{name}' is used more than once")
        if item.get("type", "console") != "console":
            problems.append(f"{label}: type '{item.get('type')}' is not supported (use console)")
        stream = item.get("stream", "stderr")
        if stream not in STREAMS:
            problems.append(f"{label}: stream '{stream}' is not supported (use {', '.join(STREAMS)})")
        level = _level(item.get("level", DEFAULT_LOG_LEVEL), f"{label}.level", problems)
        if len(problems) == before and level is not None:
            result.append(Destination(name=str(name), stream=str(stream), level=level))
    return tuple(result) or default


def parse_logging_settings(document: Any) -> LoggingSettings:
    """Build settings from a parsed document. Anything invalid is skipped and listed in ``problems``."""
    if document is None:
        return LoggingSettings()
    if not isinstance(document, Mapping) or not isinstance(document.get("logging"), Mapping):
        return LoggingSettings(problems=("the file must have a top-level 'logging' section",))
    problems: list[str] = []
    unknown_top = sorted(set(map(str, document)) - {"logging"})
    if unknown_top:
        problems.append(f"unknown top-level key(s): {', '.join(unknown_top)}")
    section = document["logging"]
    unknown = sorted(set(map(str, section)) - _SECTION_KEYS)
    if unknown:
        problems.append(f"logging: unknown key(s): {', '.join(unknown)}")
    level = _level(section["level"], "level", problems) if "level" in section else None
    style, fields, static_fields = _format(section.get("format"), problems)
    return LoggingSettings(
        level=level or DEFAULT_LOG_LEVEL,
        style=style,
        fields=fields,
        static_fields=static_fields,
        destinations=_destinations(section.get("destinations"), problems),
        loggers=_levels(section.get("loggers"), "loggers", True, problems),
        third_party=_levels(section.get("third_party"), "third_party", False, problems),
        disabled_events=_events(section.get("disabled_events"), problems),
        problems=tuple(problems),
    )


def _read(path: Path) -> tuple[Any, str | None]:
    """Return ``(document, problem)``; a problem means the file could not be read."""
    try:
        import yaml  # comes from the dependencies layer

        return yaml.safe_load(path.read_text(encoding="utf-8")), None
    except ImportError:
        return None, "PyYAML is not available, so the logging file was not read"
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"the logging file could not be read ({type(exc).__name__})"
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" (line {mark.line + 1}, column {mark.column + 1})" if mark is not None else ""
        return None, f"the logging file is not valid YAML{where}"


def load_logging_settings(
    path: str | os.PathLike[str] | None = None, env: Mapping[str, str] | None = None
) -> LoggingSettings:
    """Load the logging configuration; never raises."""
    environment = os.environ if env is None else env
    configured = (environment.get(LOGGING_FILE_ENV) or "").strip()
    location = Path(path) if path else Path(configured) if configured else DEFAULT_LOGGING_FILE
    document, read_problem = _read(location)
    settings = parse_logging_settings(document)
    problems = list(settings.problems)
    if read_problem:
        problems.insert(0, read_problem)
    level = settings.level
    override = (environment.get(LOG_LEVEL_ENV) or "").strip()
    if override:
        level = _level(override, LOG_LEVEL_ENV, problems) or level
    return LoggingSettings(
        level=level,
        style=settings.style,
        fields=settings.fields,
        static_fields=settings.static_fields,
        destinations=settings.destinations,
        loggers=settings.loggers,
        third_party=settings.third_party,
        disabled_events=settings.disabled_events,
        problems=tuple(problems),
    )
