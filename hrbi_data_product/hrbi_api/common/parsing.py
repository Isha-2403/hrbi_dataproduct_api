"""Parse values returned by the database into typed Python values.

JSONB columns reach Python as native lists and dicts (the pg8000 driver decodes them) or, from other sources, as JSON
text; timestamptz columns arrive as timezone-aware ``datetime`` objects, and boolean columns as ``bool``. These
helpers accept either the native Python value or its JSON-text form so repositories stay simple.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time
from typing import Any


def parse_optional_string(value: Any) -> str | None:
    """Convert a value to trimmed text, returning None when it is blank or absent."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def parse_bool(value: Any, default: bool = False) -> bool:
    """Parse a boolean, accepting common textual forms; raise for anything else."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"t", "true", "1", "y", "yes"}:
        return True
    if text in {"f", "false", "0", "n", "no"}:
        return False
    raise ValueError(f"Unsupported boolean value: {value!r}")


def parse_int(value: Any, default: int = 0) -> int:
    """Parse an integer, using the default for empty input."""
    if value is None:
        return default
    if isinstance(value, bool):
        raise ValueError(f"Invalid integer value: {value!r}")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    text = str(value).strip()
    if not text:
        return default
    try:
        return int(text)
    except ValueError as exc:
        raise ValueError(f"Invalid integer value: {value!r}") from exc


def parse_json_array(value: Any) -> list[Any]:
    """Parse a VARIANT array (JSON text or native list) into a list.

    ``None`` and empty text give an empty list. A scalar JSON value is wrapped in a
    list. Malformed JSON raises ``ValueError`` so the caller can report the bad row.
    """
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError("Malformed JSON array value") from exc
        if parsed is None:
            return []
        return parsed if isinstance(parsed, list) else [parsed]
    return [value]


def parse_string_list(value: Any) -> list[str]:
    """Parse a VARIANT array of strings, trimming each item and dropping blanks."""
    return [text for item in parse_json_array(value) if (text := parse_optional_string(item))]


def parse_interface_names(value: Any) -> list[str]:
    """Parse an interfaces array that holds names or interface objects.

    The Config Store may hold ``["standard-query"]`` or
    ``[{"type": "standard-query", "api_version": "v2", ...}]``; both yield names.
    """
    names: list[str] = []
    for item in parse_json_array(value):
        if isinstance(item, dict):
            item = item.get("type")
        name = parse_optional_string(item)
        if name:
            names.append(name)
    return names


def parse_dict_list(value: Any) -> list[dict[str, Any]]:
    """Parse a VARIANT array and keep only its object entries (for example base filters)."""
    return [item for item in parse_json_array(value) if isinstance(item, dict)]


def parse_timestamp(value: Any) -> datetime | None:
    """Parse a datetime, date, or ISO text into a timezone-aware UTC datetime."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime.combine(value, time.min)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise ValueError(f"Unsupported datetime value: {value!r}") from exc
    else:
        raise ValueError(f"Unsupported datetime value: {value!r}")
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def parse_field_definitions(value: Any) -> list[dict[str, Any]]:
    """Convert a ``fields`` array (names or objects) into normalized definitions."""
    definitions: list[dict[str, Any]] = []
    for item in parse_json_array(value):
        if isinstance(item, str):
            name = item.strip()
            if name:
                definitions.append(
                    {
                        "name": name,
                        "type": "unknown",
                        "selectable": True,
                        "filter_ops": [],
                        "shared_filter": False,
                    }
                )
        elif isinstance(item, dict):
            name = str(item.get("name") or item.get("field_name") or "").strip()
            if not name:
                continue
            definitions.append(
                {
                    "name": name,
                    "type": str(item.get("type") or "unknown").strip() or "unknown",
                    "selectable": parse_bool(item.get("selectable"), default=True),
                    "filter_ops": parse_string_list(item.get("filter_ops")),
                    "shared_filter": parse_bool(item.get("shared_filter"), default=False),
                }
            )
    return definitions
