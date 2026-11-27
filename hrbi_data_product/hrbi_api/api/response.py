"""JSON responses in the shape API Gateway expects from a Lambda proxy integration."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from hrbi_api.models.errors import ApiError, InternalError

REQUEST_ID_HEADER = "X-Request-Id"  # returned on every response; the same id is on every log line of the request

_BASE_HEADERS = {
    "Content-Type": "application/json; charset=utf-8",
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}


@dataclass(frozen=True)
class ApiResponse:
    """A status, a JSON-serializable body, and extra headers."""

    status_code: int
    body: Any
    headers: dict[str, str] = field(default_factory=dict)
    error_code: str | None = None

    def with_headers(self, **headers: str) -> ApiResponse:
        """Return a copy with additional headers."""
        return ApiResponse(self.status_code, self.body, {**self.headers, **headers}, self.error_code)

    def to_lambda_response(self) -> dict[str, Any]:
        """Serialize for API Gateway (HTTP API payload 2.0 and REST API proxy both accept this)."""
        return {
            "statusCode": self.status_code,
            "headers": {**_BASE_HEADERS, **self.headers},
            "body": json.dumps(self.body, default=str, separators=(",", ":")),
            "isBase64Encoded": False,
        }


_LAST_RESORT_BODY = '{"error":"internal_error","message":"An unexpected internal error occurred.","details":{}}'


def last_resort_response(request_id: str) -> dict[str, Any]:
    """Return a 500 built only from constants, for when even building the normal answer has failed."""
    return {
        "statusCode": 500,
        "headers": {**_BASE_HEADERS, REQUEST_ID_HEADER: request_id},
        "body": _LAST_RESORT_BODY,
        "isBase64Encoded": False,
    }


def ok(body: Any, status_code: int = 200) -> ApiResponse:
    """Build a success response."""
    return ApiResponse(status_code=status_code, body=body)


def error_response(error: ApiError) -> ApiResponse:
    """Build the error body: ``{"error": code, "message": text, "details": {...}}``."""
    return ApiResponse(
        status_code=error.status_code,
        body={"error": error.code, "message": error.message, "details": error.details},
        headers=dict(error.headers),
        error_code=error.code,
    )


def unexpected_error_response() -> ApiResponse:
    """Build the generic 500 used when an exception is not a known ApiError.

    Nothing about the underlying exception is exposed to the caller.
    """
    return error_response(InternalError())
