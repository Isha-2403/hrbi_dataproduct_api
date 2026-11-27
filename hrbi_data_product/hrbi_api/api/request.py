"""Normalize API Gateway proxy events (HTTP API payload 2.0 and REST API 1.0) into one shape."""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import unquote

from hrbi_api.models.errors import InvalidRequestError

NOT_HTTP_MESSAGE = "The request event is not a valid HTTP request."


@dataclass(frozen=True)
class ApiRequest:
    """The parts of an HTTP request the handlers need."""

    method: str
    path: str
    request_id: str
    query: Mapping[str, str] = field(default_factory=dict)
    headers: Mapping[str, str] = field(default_factory=dict)
    path_params: Mapping[str, str] = field(default_factory=dict)

    def with_path_params(self, params: Mapping[str, str]) -> ApiRequest:
        """Return a copy carrying the path parameters extracted by the router."""
        return replace(self, path_params=dict(params))


def extract_request_id(event: Any, context: Any) -> str:
    """Return a correlation id without ever raising (used before the event is validated)."""
    with contextlib.suppress(Exception):
        request_id = getattr(context, "aws_request_id", None)
        if request_id:
            return str(request_id)
        request_context = event.get("requestContext") if isinstance(event, dict) else None
        gateway_id = request_context.get("requestId") if isinstance(request_context, dict) else None
        if gateway_id:
            return str(gateway_id)
    return str(uuid.uuid4())


def _mapping(value: Any) -> Mapping[str, Any]:
    """Return ``value`` if it is a mapping, an empty mapping if it is missing, and raise 400 for anything else."""
    if value is None:
        return {}
    if isinstance(value, Mapping):
        return value
    raise InvalidRequestError(NOT_HTTP_MESSAGE)


def _strip_stage(path: str, stage: str | None) -> str:
    """HTTP APIs with a named stage include it in rawPath; routes must not depend on it."""
    if stage and stage != "$default":
        prefix = f"/{stage}"
        if path == prefix:
            return "/"
        if path.startswith(prefix + "/"):
            return path[len(prefix) :]
    return path


def parse_event(event: Any, context: Any) -> ApiRequest:
    """Build an ``ApiRequest`` from an API Gateway proxy event.

    Raises ``InvalidRequestError`` (HTTP 400) for events that are not HTTP requests, such as a
    console test invoke with an empty payload.
    """
    if not isinstance(event, dict):
        raise InvalidRequestError(NOT_HTTP_MESSAGE)
    request_context = _mapping(event.get("requestContext"))
    http_context = _mapping(request_context.get("http"))

    method = http_context.get("method") or event.get("httpMethod")
    raw_path = event.get("rawPath") if http_context else event.get("path")
    if not method or not raw_path:
        raise InvalidRequestError(NOT_HTTP_MESSAGE)

    path = str(raw_path)
    if http_context:  # HTTP API (payload 2.0): rawPath carries the stage and is percent-encoded
        path = unquote(_strip_stage(path, request_context.get("stage")))
    if len(path) > 1:
        path = path.rstrip("/") or "/"

    query = {str(k): "" if v is None else str(v) for k, v in _mapping(event.get("queryStringParameters")).items()}
    headers = {str(k).lower(): str(v) for k, v in _mapping(event.get("headers")).items() if v is not None}
    return ApiRequest(
        method=str(method).upper(),
        path=path,
        request_id=extract_request_id(event, context),
        query=query,
        headers=headers,
    )
