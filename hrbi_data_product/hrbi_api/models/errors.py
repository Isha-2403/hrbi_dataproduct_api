"""Domain errors. Each carries a stable error code and an HTTP status.

Messages and details are written to be returned to API callers, so they must never contain
credentials, stack traces, or internal error text.
"""

from __future__ import annotations

from typing import Any


class ApiError(Exception):
    """Base class: a failure that maps to one HTTP status and one error code."""

    status_code: int = 500
    code: str = "internal_error"
    default_message: str = "An unexpected internal error occurred."

    def __init__(
        self,
        message: str | None = None,
        details: dict[str, Any] | None = None,
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message or self.default_message)
        self.message = message or self.default_message
        self.details = details or {}
        self.headers = headers or {}


class InvalidRequestError(ApiError):
    """The request is malformed (400)."""

    status_code = 400
    code = "invalid_request"
    default_message = "The request is invalid."


class UnsupportedParameterError(ApiError):
    """The request carries a parameter this operation does not accept (400)."""

    status_code = 400
    code = "unsupported_parameter"
    default_message = "The request contains an unsupported parameter."


class InvalidInterfaceError(ApiError):
    """The requested interface is not one the platform supports."""

    status_code = 400
    code = "invalid_interface"
    default_message = "The requested interface is not supported."


class InvalidColumnError(ApiError):
    """A grant names a column that is not in the product configuration."""

    status_code = 400
    code = "invalid_column"
    default_message = "A column is not part of the data product."


class InvalidFilterError(ApiError):
    """A grant base filter names a field that is not in the product configuration."""

    status_code = 400
    code = "invalid_filter"
    default_message = "A filter field is not part of the data product."


class NoActiveGrantError(ApiError):
    """No ACTIVE access grant covers the request."""

    status_code = 403
    code = "no_active_grant"
    default_message = "No active grant found for the request."


class AccountRevokedError(ApiError):
    """The grant's service account is not ACTIVE."""

    status_code = 403
    code = "account_revoked"
    default_message = "The service account for this grant is not active."


class UnknownApiVersionError(ApiError):
    """The API version in the path has no config-version mapping."""

    status_code = 404
    code = "unknown_api_version"
    default_message = "The API version is not supported."


class UnknownDataProductError(ApiError):
    """The data product is not configured (or has no active configuration)."""

    status_code = 404
    code = "unknown_data_product"
    default_message = "The data product was not found."


class RouteNotFoundError(ApiError):
    """No route matches the request path (404)."""

    status_code = 404
    code = "not_found"
    default_message = "The requested resource was not found."


class MethodNotAllowedError(ApiError):
    """The path exists but not for this HTTP method (405)."""

    status_code = 405
    code = "method_not_allowed"
    default_message = "The requested method is not allowed for this resource."


class NotAvailableEndpointError(ApiError):
    """The endpoint is declared but has no implementation yet (501)."""

    status_code = 501
    code = "not_available"
    default_message = "This endpoint is not implemented yet."


class ConfigurationError(ApiError):
    """Stored data or the Lambda's own configuration is missing or inconsistent (500)."""

    status_code = 500
    code = "configuration_error"
    default_message = "The service is not configured correctly."


class InternalError(ApiError):
    """An unexpected failure that is not the caller's fault (500)."""

    status_code = 500
    code = "internal_error"
    default_message = "An unexpected internal error occurred."


class UpstreamUnavailableError(ApiError):
    """The database or Secrets Manager could not be reached or did not answer in time."""

    status_code = 503
    code = "upstream_unavailable"
    default_message = "A required upstream service is temporarily unavailable."
