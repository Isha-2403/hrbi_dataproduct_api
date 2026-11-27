"""Read a YAML configuration file safely.

PyYAML comes from the dependencies layer, so it is imported when a file is read. Failures are logged in full and
raised as a generic ``ConfigurationError``, so file paths and parser messages never reach a caller.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from hrbi_api.common.logging_config import log_event
from hrbi_api.models.errors import ConfigurationError

GENERIC_MESSAGE = "The service is not configured correctly."


def read_yaml(path: Path, event_prefix: str) -> Any:
    """Return the parsed document. ``event_prefix`` names the log events, e.g. ``endpoint_config``."""
    try:
        import yaml  # imported here: it comes from the dependencies layer
    except ImportError as exc:
        log_event(
            logging.ERROR,
            "third_party_packages_missing",
            outcome="error",
            missing_module=getattr(exc, "name", None),
            hint="attach the dependencies layer (PyYAML) to this function",
        )
        raise ConfigurationError(GENERIC_MESSAGE) from exc
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        log_event(
            logging.ERROR, f"{event_prefix}_unreadable", outcome="error", file=str(path), error_type=type(exc).__name__
        )
        raise ConfigurationError(GENERIC_MESSAGE) from exc
    try:
        document = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" (line {mark.line + 1}, column {mark.column + 1})" if mark is not None else ""
        problem = f"not valid YAML: {getattr(exc, 'problem', None) or type(exc).__name__}{where}"
        log_event(logging.ERROR, f"{event_prefix}_invalid", outcome="error", file=str(path), problems=[problem])
        raise ConfigurationError(GENERIC_MESSAGE) from exc
    log_event(logging.INFO, f"{event_prefix}_file_read", file=str(path), characters=len(text))
    return document
