"""The application: parse the event, route it, run the handler, and always return a response."""

from __future__ import annotations

import logging
import time
from typing import Any

from hrbi_api.api.request import ApiRequest, extract_request_id, parse_event
from hrbi_api.api.response import (
    REQUEST_ID_HEADER,
    ApiResponse,
    error_response,
    last_resort_response,
    unexpected_error_response,
)
from hrbi_api.api.router import Route, Router
from hrbi_api.common.clock import elapsed_ms
from hrbi_api.common.logging_config import log_event, request_scope, set_context
from hrbi_api.models.errors import ApiError, InternalError, UnsupportedParameterError


def _log_level(status_code: int) -> int:
    """ERROR for server faults (5xx); WARNING for client errors (4xx) and for 501, a placeholder rather than a fault."""
    if status_code >= 500 and status_code != 501:
        return logging.ERROR
    return logging.WARNING if status_code >= 400 else logging.INFO


def to_error_response(exc: BaseException) -> ApiResponse:
    """Map any exception to a safe response: known ApiErrors by status, everything else a generic 500."""
    if isinstance(exc, ApiError):
        return error_response(exc)
    return unexpected_error_response()


def _remaining_ms(context: Any) -> int | None:
    """Milliseconds Lambda still allows this invocation, or None outside Lambda."""
    remaining = getattr(context, "get_remaining_time_in_millis", None)
    return remaining() if callable(remaining) else None


def _invocation_details(context: Any) -> dict[str, Any]:
    """What Lambda tells us about this invocation: names and numbers only."""
    return {
        "function_name": getattr(context, "function_name", None),
        "memory_limit_mb": getattr(context, "memory_limit_in_mb", None),
        "remaining_ms": _remaining_ms(context),
    }


class Application:
    """Handle one API Gateway event for one Lambda. ``handle`` never raises."""

    def __init__(self, lambda_name: str, router: Router) -> None:
        self._lambda_name = lambda_name
        self._router = router

    @property
    def router(self) -> Router:
        """The routes this application serves."""
        return self._router

    def handle(self, event: Any, context: Any) -> dict[str, Any]:
        """Return an API Gateway proxy response for the event. Nothing in here can raise."""
        started = time.perf_counter()
        request_id = extract_request_id(event, context)
        try:
            with request_scope(request_id):
                request, response = self._dispatch(event, context)
                response = response.with_headers(**{REQUEST_ID_HEADER: request_id})
                status = response.status_code
                log_event(
                    _log_level(status),
                    "request_completed",
                    lambda_name=self._lambda_name,
                    method=request.method if request else None,
                    path=request.path if request else None,
                    status_code=status,
                    outcome="error" if status >= 400 else "success",
                    error_code=response.error_code,
                    latency_ms=elapsed_ms(started),
                    remaining_ms=_remaining_ms(context),
                )
                return response.to_lambda_response()
        except Exception:  # building the answer itself failed: still return a valid one
            log_event(
                logging.ERROR,
                "response_build_failed",
                exc_info=True,
                lambda_name=self._lambda_name,
                request_id=request_id,
            )
            return last_resort_response(request_id)

    def _dispatch(self, event: Any, context: Any) -> tuple[ApiRequest | None, ApiResponse]:
        """Parse, route and handle the event. A known error becomes its response; any other exception becomes a 500."""
        request: ApiRequest | None = None
        try:
            request = parse_event(event, context)
            log_event(
                logging.INFO,
                "request_received",
                lambda_name=self._lambda_name,
                method=request.method,
                path=request.path,
                query_parameters=sorted(request.query),  # names only: values can identify a person
                **_invocation_details(context),
            )
            route, path_params = self._router.resolve(request)
            set_context(operation_id=route.operation_id)  # every later log line of this request names the operation
            log_event(
                logging.INFO,
                "route_resolved",
                route=route.public_path,
                path_parameters=path_params,
                allowed_query_parameters=sorted(route.allowed_query_params),
            )
            self._reject_unsupported_query_params(route, request)
            handler_started = time.perf_counter()
            log_event(
                logging.INFO, "handler_started", handler=getattr(route.handler, "__qualname__", repr(route.handler))
            )
            response = route.handler(request.with_path_params(path_params))
            self._check_response(route, response)
            log_event(
                logging.INFO,
                "handler_finished",
                status_code=response.status_code,
                duration_ms=elapsed_ms(handler_started),
            )
        except ApiError as exc:
            level = _log_level(exc.status_code)
            log_event(
                level,
                "request_rejected",
                exc_info=exc if level == logging.ERROR else False,
                error_code=exc.code,
                status_code=exc.status_code,
                error_message=exc.message,
            )
            return request, error_response(exc)
        except Exception as exc:  # the last line of defence; never leak internals to the caller
            log_event(logging.ERROR, "request_failed", exc_info=True, exception_type=type(exc).__name__)
            return request, unexpected_error_response()
        return request, response

    @staticmethod
    def _check_response(route: Route, response: Any) -> None:
        """Refuse a handler result that is not an ``ApiResponse``, and say which handler returned it."""
        if not isinstance(response, ApiResponse):
            log_event(
                logging.ERROR,
                "handler_returned_invalid_response",
                operation=route.operation_id,
                returned_type=type(response).__name__,
            )
            raise InternalError

    @staticmethod
    def _reject_unsupported_query_params(route: Route, request: ApiRequest) -> None:
        """Reject unknown query parameters: a role or any other unknown field is a 400."""
        unknown = sorted(set(request.query) - route.allowed_query_params)
        if unknown:
            raise UnsupportedParameterError(
                "The request contains unsupported parameters: " + ", ".join(unknown),
                {"parameters": unknown, "allowed_parameters": sorted(route.allowed_query_params)},
            )
