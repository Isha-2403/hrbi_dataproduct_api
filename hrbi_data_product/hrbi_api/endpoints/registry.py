"""The endpoint registry: loads and validates ``endpoints.yaml``, the single source of truth for the API's endpoints.

``HRBI_ENDPOINTS_FILE`` overrides the file location. To implement an endpoint, add its handler to the Lambda's
``HANDLERS`` and set ``implemented: true`` in the file.
"""

from __future__ import annotations

import logging
import os
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from hrbi_api.api.path_template import parameter_names, public_path
from hrbi_api.common.clock import elapsed_ms
from hrbi_api.common.logging_config import log_event
from hrbi_api.config.caller_rules import CallerRules
from hrbi_api.config.settings import ENV_PREFIX
from hrbi_api.config.yaml_file import GENERIC_MESSAGE, read_yaml
from hrbi_api.models.errors import ConfigurationError

ENDPOINTS_FILE_ENV = f"{ENV_PREFIX}ENDPOINTS_FILE"
DEFAULT_ENDPOINTS_FILE = Path(__file__).with_name("endpoints.yaml")

# The interface that marks the discovery endpoint (the one that lists the others). The endpoint is found by this, not by
# its URL, so its path can be changed in endpoints.yaml without a code change. Exactly one endpoint must use it.
DISCOVERY_INTERFACE = "discovery"

_HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
_TOP_LEVEL_KEYS = frozenset({"path_patterns", "lambdas", "interfaces", "caller", "statuses", "endpoints"})
_STATUS_KEYS = ("available", "not_implemented")
_CALLER_KEYS = frozenset({"parameter", "max_length", "reject_control_characters"})
MAX_ALLOWED_CALLER_LENGTH = 1000  # the file may not ask for a limit above this
_REQUIRED_KEYS = ("operation_id", "method", "path", "lambda", "interface", "summary", "description")
_OPTIONAL_KEYS = ("implemented", "listed", "query_parameters")
_PARAMETER_NAME = re.compile(r"^[a-z_][a-z0-9_]*$")
_LAMBDA_NAME = re.compile(r"^[a-z_][a-z0-9_]*$")  # also a Python module name: it becomes part of the Handler setting
_INTERFACE_NAME = re.compile(r"^[a-z][a-z0-9-]*$")
_QUERY_PARAMETER = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")
_BRACED = re.compile(r"\{([^{}]*)\}")


@dataclass(frozen=True)
class EndpointSpec:
    """One endpoint: what it is, which Lambda serves it, and whether it does anything yet."""

    operation_id: str
    method: str
    template: str
    summary: str
    description: str
    lambda_name: str
    interface: str
    implemented: bool = False
    listed: bool = True  # False: the route works but is left out of the GET /endpoints response
    query_parameters: frozenset[str] = field(default_factory=frozenset)

    @property
    def path(self) -> str:
        """The path as shown to consumers, without regex constraints."""
        return public_path(self.template)

    @property
    def path_parameters(self) -> list[str]:
        """The path parameter names, in order."""
        return parameter_names(self.template)


@dataclass(frozen=True)
class EndpointStatuses:
    """The words ``GET /endpoints`` shows as an endpoint's status."""

    available: str
    not_implemented: str


@dataclass(frozen=True)
class EndpointConfig:
    """Everything endpoints.yaml defines."""

    endpoints: tuple[EndpointSpec, ...]
    caller: CallerRules
    statuses: EndpointStatuses


class EndpointConfigError(Exception):
    """Internal: the endpoint file has problems. All of them are collected so they can be fixed in one pass."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


# ------------------------------------------------------------------ validation of the parsed document
def _patterns(value: Any, problems: list[str]) -> dict[str, str]:
    """Validate ``path_patterns``: parameter name -> regular expression."""
    if not isinstance(value, Mapping) or not value:
        problems.append("path_patterns must be a non-empty mapping of parameter name to regular expression")
        return {}
    valid: dict[str, str] = {}
    for name, pattern in value.items():
        if not isinstance(name, str) or not _PARAMETER_NAME.match(name):
            problems.append(
                f"path_patterns: '{name}' is not a valid parameter name (use lower-case letters, digits, _)"
            )
        elif not isinstance(pattern, str) or not pattern.strip():
            problems.append(f"path_patterns.{name}: the pattern must be a non-empty string")
        elif "{" in pattern or "}" in pattern:
            problems.append(f"path_patterns.{name}: the pattern must not contain braces")
        else:
            try:
                re.compile(pattern)
            except re.error as exc:
                problems.append(f"path_patterns.{name}: not a valid regular expression ({exc})")
            else:
                valid[name] = pattern
    return valid


def _names(value: Any, key: str, shape: re.Pattern[str], problems: list[str]) -> list[str]:
    """Validate a list of unique names such as ``lambdas`` or ``interfaces``."""
    if not isinstance(value, list) or not value:
        problems.append(f"{key} must be a non-empty list")
        return []
    names: list[str] = []
    for item in value:
        if not isinstance(item, str) or not shape.match(item):
            problems.append(f"{key}: '{item}' is not a valid name")
        elif item in names:
            problems.append(f"{key}: '{item}' is listed more than once")
        else:
            names.append(item)
    return names


def _template(path: str, patterns: Mapping[str, str], label: str, problems: list[str]) -> str | None:
    """Turn ``/x/{name}`` into the router's ``/x/{name:regex}`` using ``path_patterns``."""
    before = len(problems)
    if not path.startswith("/") or any(ch.isspace() for ch in path):
        problems.append(f"{label}: path must start with / and contain no spaces")
    seen: list[str] = []
    for content in _BRACED.findall(path):
        if not _PARAMETER_NAME.match(content):
            problems.append(
                f"{label}: '{{{content}}}' is not allowed in a path; write {{name}} and define it in path_patterns"
            )
        elif content not in patterns:
            problems.append(f"{label}: path parameter '{content}' has no entry in path_patterns")
        elif content in seen:
            problems.append(f"{label}: path parameter '{content}' appears twice")
        seen.append(content)
    outside = _BRACED.sub("", path)
    if "{" in outside or "}" in outside:
        problems.append(f"{label}: the path has an unbalanced brace")
    if len(problems) > before:
        return None
    return _BRACED.sub(lambda m: "{" + m.group(1) + ":" + patterns[m.group(1)] + "}", path)


@dataclass(frozen=True)
class _Vocabulary:
    """What an endpoint entry may refer to: path patterns, Lambda names and interface names."""

    patterns: Mapping[str, str]
    lambdas: list[str]
    interfaces: list[str]


def _required_text(item: Mapping[str, Any], label: str, problems: list[str]) -> dict[str, str]:
    """Return the required text fields of an entry, reporting each one that is missing or empty."""
    text: dict[str, str] = {}
    for key in _REQUIRED_KEYS:
        value = item.get(key)
        if not isinstance(value, str) or not value.strip():
            problems.append(f"{label}: '{key}' is required and must be text")
        else:
            text[key] = value.strip()
    return text


def _check_references(text: Mapping[str, str], vocabulary: _Vocabulary, label: str, problems: list[str]) -> None:
    """Check that the method, Lambda and interface of an entry are known."""
    if "method" in text and text["method"].upper() not in _HTTP_METHODS:
        problems.append(f"{label}: method '{text['method']}' must be one of {', '.join(sorted(_HTTP_METHODS))}")
    if "lambda" in text and text["lambda"] not in vocabulary.lambdas:
        problems.append(f"{label}: lambda '{text['lambda']}' is not listed under lambdas")
    if "interface" in text and text["interface"] not in vocabulary.interfaces:
        problems.append(f"{label}: interface '{text['interface']}' is not listed under interfaces")


def _flags(item: Mapping[str, Any], label: str, problems: list[str]) -> dict[str, bool]:
    """Return ``implemented`` and ``listed`` (defaulting to false and true), reporting any that is not a boolean."""
    flags: dict[str, bool] = {}
    for key, default in (("implemented", False), ("listed", True)):
        value = item.get(key, default)
        if isinstance(value, bool):
            flags[key] = value
        else:
            problems.append(f"{label}: '{key}' must be true or false")
    return flags


def _query_parameters(item: Mapping[str, Any], label: str, problems: list[str]) -> list[str]:
    """Return the query parameter names an entry accepts, reporting invalid or repeated ones."""
    parameters = item.get("query_parameters", [])
    if not isinstance(parameters, list):
        problems.append(f"{label}: 'query_parameters' must be a list")
        return []
    names: list[str] = []
    for parameter in parameters:
        if not isinstance(parameter, str) or not _QUERY_PARAMETER.match(parameter):
            problems.append(f"{label}: query parameter '{parameter}' is not a valid name")
        elif parameter in names:
            problems.append(f"{label}: query parameter '{parameter}' is listed more than once")
        else:
            names.append(parameter)
    return names


def _endpoint(item: Any, index: int, vocabulary: _Vocabulary, problems: list[str]) -> EndpointSpec | None:
    """Validate one entry of ``endpoints``; return its spec, or ``None`` if it has problems."""
    label = f"endpoint #{index}"
    if not isinstance(item, Mapping):
        problems.append(f"{label}: must be a mapping")
        return None
    if isinstance(item.get("operation_id"), str) and item["operation_id"].strip():
        label = f"endpoint #{index} ({item['operation_id'].strip()})"
    before = len(problems)

    unknown = sorted(set(map(str, item)) - set(_REQUIRED_KEYS) - set(_OPTIONAL_KEYS))
    if unknown:
        problems.append(f"{label}: unknown key(s): {', '.join(unknown)}")
    text = _required_text(item, label, problems)
    _check_references(text, vocabulary, label, problems)
    template = _template(text["path"], vocabulary.patterns, label, problems) if "path" in text else None
    flags = _flags(item, label, problems)
    query = _query_parameters(item, label, problems)

    if len(problems) > before or template is None:
        return None
    return EndpointSpec(
        operation_id=text["operation_id"],
        method=text["method"].upper(),
        template=template,
        summary=text["summary"],
        description=text["description"],
        lambda_name=text["lambda"],
        interface=text["interface"],
        implemented=flags["implemented"],
        listed=flags["listed"],
        query_parameters=frozenset(query),
    )


def _caller(value: Any, problems: list[str]) -> CallerRules | None:
    """Validate the ``caller`` section."""
    if not isinstance(value, Mapping):
        problems.append("caller must be a mapping with parameter, max_length and reject_control_characters")
        return None
    before = len(problems)
    unknown = sorted(set(map(str, value)) - _CALLER_KEYS)
    if unknown:
        problems.append(f"caller: unknown key(s): {', '.join(unknown)}")
    parameter = value.get("parameter")
    if not isinstance(parameter, str) or not _QUERY_PARAMETER.match(parameter):
        problems.append("caller.parameter is required and must be a valid query parameter name")
    max_length = value.get("max_length")
    if (
        isinstance(max_length, bool)
        or not isinstance(max_length, int)
        or not 1 <= max_length <= MAX_ALLOWED_CALLER_LENGTH
    ):
        problems.append(f"caller.max_length must be a whole number from 1 to {MAX_ALLOWED_CALLER_LENGTH}")
    reject = value.get("reject_control_characters")
    if not isinstance(reject, bool):
        problems.append("caller.reject_control_characters must be true or false")
    if (
        len(problems) == before
        and isinstance(parameter, str)
        and isinstance(max_length, int)
        and isinstance(reject, bool)
    ):
        return CallerRules(parameter=parameter, max_length=max_length, reject_control_characters=reject)
    return None


def _statuses(value: Any, problems: list[str]) -> EndpointStatuses | None:
    """Validate the ``statuses`` section: one word for an endpoint that works and one for a placeholder."""
    if not isinstance(value, Mapping):
        problems.append(f"statuses must be a mapping with {' and '.join(_STATUS_KEYS)}")
        return None
    before = len(problems)
    unknown = sorted(set(map(str, value)) - set(_STATUS_KEYS))
    if unknown:
        problems.append(f"statuses: unknown key(s): {', '.join(unknown)}")
    words: dict[str, str] = {}
    for key in _STATUS_KEYS:
        word = value.get(key)
        if not isinstance(word, str) or not word.strip() or any(ch.isspace() for ch in word.strip()):
            problems.append(f"statuses.{key} is required and must be one word")
        else:
            words[key] = word.strip()
    if len(words) == len(_STATUS_KEYS) and words["available"] == words["not_implemented"]:
        problems.append("statuses: the two words must differ")
    if len(problems) > before:
        return None
    return EndpointStatuses(available=words["available"], not_implemented=words["not_implemented"])


def parse_endpoint_config(document: Any) -> EndpointConfig:
    """Validate a parsed YAML document and return its contents; raise ``EndpointConfigError`` listing every problem."""
    if not isinstance(document, Mapping):
        raise EndpointConfigError(["the file must contain path_patterns, lambdas, interfaces and endpoints"])
    problems: list[str] = []
    unknown = sorted(set(map(str, document)) - _TOP_LEVEL_KEYS)
    if unknown:
        problems.append(f"unknown top-level key(s): {', '.join(unknown)}")
    patterns = _patterns(document.get("path_patterns"), problems)
    lambdas = _names(document.get("lambdas"), "lambdas", _LAMBDA_NAME, problems)
    interfaces = _names(document.get("interfaces"), "interfaces", _INTERFACE_NAME, problems)
    caller = _caller(document.get("caller"), problems)
    statuses = _statuses(document.get("statuses"), problems)

    entries = document.get("endpoints")
    if not isinstance(entries, list) or not entries:
        problems.append("endpoints must be a non-empty list")
        entries = []

    vocabulary = _Vocabulary(patterns, lambdas, interfaces)
    specs: list[EndpointSpec] = []
    for index, entry in enumerate(entries, start=1):
        spec = _endpoint(entry, index, vocabulary, problems)
        if spec is not None:
            specs.append(spec)
    operation_ids: dict[str, int] = {}
    routes: dict[tuple[str, str], str] = {}
    for spec in specs:
        operation_ids[spec.operation_id] = operation_ids.get(spec.operation_id, 0) + 1
        previous = routes.setdefault((spec.method, spec.path), spec.operation_id)
        if previous != spec.operation_id:
            problems.append(f"{spec.method} {spec.path} is defined by both '{previous}' and '{spec.operation_id}'")
    problems.extend(f"operation_id '{op}' is used {count} times" for op, count in operation_ids.items() if count > 1)
    discovery = [spec.operation_id for spec in specs if spec.interface == DISCOVERY_INTERFACE]
    if len(discovery) != 1 and not any(problem.startswith("endpoint #") for problem in problems):
        problems.append(
            f"exactly one endpoint must use the '{DISCOVERY_INTERFACE}' interface (found {len(discovery)}: "
            f"{', '.join(discovery) or 'none'})"
        )
    if caller is not None and not any(caller.parameter in spec.query_parameters for spec in specs):
        problems.append(
            f"caller.parameter '{caller.parameter}' is not accepted by any endpoint (add it to query_parameters)"
        )
    if problems or caller is None or statuses is None:
        raise EndpointConfigError(problems)
    return EndpointConfig(endpoints=tuple(specs), caller=caller, statuses=statuses)


# ------------------------------------------------------------------ loading
def load_config(path: str | os.PathLike[str] | None = None) -> EndpointConfig:
    """Load and validate the endpoint file (``HRBI_ENDPOINTS_FILE``, else the ``endpoints.yaml`` beside this module)."""
    started = time.perf_counter()
    configured = (os.environ.get(ENDPOINTS_FILE_ENV) or "").strip()
    location = Path(path) if path else Path(configured) if configured else DEFAULT_ENDPOINTS_FILE
    document = read_yaml(location, "endpoint_config")
    try:
        config = parse_endpoint_config(document)
    except EndpointConfigError as exc:
        log_event(logging.ERROR, "endpoint_config_invalid", outcome="error", file=str(location), problems=exc.problems)
        raise ConfigurationError(GENERIC_MESSAGE) from exc
    log_event(
        logging.INFO,
        "endpoint_config_loaded",
        file=str(location),
        endpoint_count=len(config.endpoints),
        operations=[spec.operation_id for spec in config.endpoints],
        caller_parameter=config.caller.parameter,
        duration_ms=elapsed_ms(started),
    )
    return config


def load_endpoints(path: str | os.PathLike[str] | None = None) -> tuple[EndpointSpec, ...]:
    """Load and validate the file, returning just its endpoints."""
    return load_config(path).endpoints


@cache
def get_config() -> EndpointConfig:
    """Return the validated file, loaded once per environment; a failed load is retried."""
    return load_config()


def get_endpoints() -> tuple[EndpointSpec, ...]:
    """Every endpoint defined in the file."""
    return get_config().endpoints


def get_caller_rules() -> CallerRules:
    """How the caller is identified: the query parameter's name and its limits."""
    return get_config().caller


def get_statuses() -> EndpointStatuses:
    """The words ``GET /endpoints`` shows as an endpoint's status."""
    return get_config().statuses


def endpoint_for(operation_id: str) -> EndpointSpec:
    """Return one endpoint's configuration, found by its ``operation_id``."""
    for spec in get_endpoints():
        if spec.operation_id == operation_id:
            return spec
    log_event(logging.ERROR, "endpoint_not_configured", outcome="error", operation_id=operation_id)
    raise ConfigurationError(GENERIC_MESSAGE)


def endpoints_for(lambda_name: str) -> tuple[EndpointSpec, ...]:
    """Return the endpoints served by one Lambda (empty for an unknown name)."""
    return tuple(spec for spec in get_endpoints() if spec.lambda_name == lambda_name)


def discovery_operation_id() -> str:
    """Return the operation id of the discovery endpoint: the one whose interface is ``discovery``."""
    for spec in get_endpoints():
        if spec.interface == DISCOVERY_INTERFACE:
            return spec.operation_id

    log_event(logging.ERROR, "discovery_endpoint_not_configured", outcome="error")
    raise ConfigurationError(GENERIC_MESSAGE)
