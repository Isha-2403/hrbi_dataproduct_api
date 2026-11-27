"""The one function every Lambda's ``lambda_handler`` delegates to."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any

from hrbi_api.api.request import extract_request_id
from hrbi_api.api.response import REQUEST_ID_HEADER, last_resort_response
from hrbi_api.api.router import Handler
from hrbi_api.application import to_error_response
from hrbi_api.common.logging_config import log_event, request_scope
from hrbi_api.factory import ApplicationFactory


def _error_response(exc: BaseException, request_id: str) -> dict[str, Any]:
    """Return the JSON answer for an exception; if even that cannot be built, the last-resort 500."""
    try:
        return to_error_response(exc).with_headers(**{REQUEST_ID_HEADER: request_id}).to_lambda_response()
    except Exception:
        log_event(logging.ERROR, "error_response_build_failed", exc_info=True, request_id=request_id)
        return last_resort_response(request_id)


def invoke(
    lambda_name: str,
    handlers: Mapping[str, Handler] | Callable[[], Mapping[str, Handler]],
    event: Any,
    context: Any,
) -> dict[str, Any]:
    """Get the application from the factory and let it handle the event. This function never raises.

    ``handlers`` may be a function that returns the mapping. It is then called here, inside the guarded part, so a
    problem while building the mapping (for example an unreadable configuration file) is answered as JSON.

    Building the application can fail (for example a wiring or configuration mistake), and so can handling the event
    if something unforeseen goes wrong. Both are logged and returned as a JSON error, so API Gateway never sees an
    unhandled Lambda error (an opaque 502).
    """
    ApplicationFactory.ensure_logging()  # first, so reading the handlers or the configuration files is logged properly
    try:
        application = ApplicationFactory.create(lambda_name, handlers() if callable(handlers) else handlers)
    except Exception as exc:
        request_id = extract_request_id(event, context)
        with request_scope(request_id):
            log_event(
                logging.ERROR,
                "application_initialization_failed",
                exc_info=True,
                lambda_name=lambda_name,
                error_type=type(exc).__name__,
            )
        return _error_response(exc, request_id)
    try:
        return application.handle(event, context)
    except Exception as exc:  # handle() is built not to raise; this is the safety net behind it
        request_id = extract_request_id(event, context)
        log_event(
            logging.ERROR, "request_handler_crashed", exc_info=True, lambda_name=lambda_name, request_id=request_id
        )
        return _error_response(exc, request_id)
