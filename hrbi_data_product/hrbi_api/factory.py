"""Build one Lambda's application once per execution environment.

The Lambda's name selects which endpoints from ``endpoints.yaml`` are registered.
"""

from __future__ import annotations

import contextlib
import logging
import re
import threading
import time
from collections.abc import Mapping

from hrbi_api.api.router import Handler, Route, Router
from hrbi_api.application import Application
from hrbi_api.common.clock import elapsed_ms
from hrbi_api.common.logging_config import configure_logging, log_event
from hrbi_api.config.logging_settings import load_logging_settings
from hrbi_api.endpoints.not_available import not_available_handler
from hrbi_api.endpoints.registry import EndpointSpec, endpoints_for
from hrbi_api.models.errors import ConfigurationError


class ApplicationFactory:
    """Build each Lambda's application on first use and return the same instance afterwards.

    A failed build is not cached, so the next invocation retries instead of the container staying broken.
    """

    _applications: dict[str, Application] = {}
    _lock = threading.Lock()
    _logging_configured = False

    @classmethod
    def create(cls, lambda_name: str, handlers: Mapping[str, Handler] | None = None) -> Application:
        """Return the shared application for ``lambda_name``, building it if needed.

        ``handlers`` maps ``operation_id`` to the function implementing it. Endpoints with no handler
        answer ``501 not_implemented``.
        """
        application = cls._applications.get(lambda_name)
        if application is None:
            with cls._lock:
                application = cls._applications.get(lambda_name)
                if application is None:
                    application = cls._build(lambda_name, handlers or {})
                    cls._applications[lambda_name] = application
        return application

    @classmethod
    def reset(cls) -> None:
        """Discard every cached application (tests and local tooling)."""
        with cls._lock:
            cls._applications.clear()
        cls._logging_configured = False

    @staticmethod
    def _build(lambda_name: str, handlers: Mapping[str, Handler]) -> Application:
        started = time.perf_counter()
        ApplicationFactory.ensure_logging()

        specs = endpoints_for(lambda_name)
        if not specs:
            log_event(logging.ERROR, "unknown_lambda_name", lambda_name=lambda_name)
            raise ConfigurationError()
        # A handler with no endpoint in endpoints.yaml is ignored, so removing an endpoint never takes the others down.
        unknown = sorted(set(handlers) - {spec.operation_id for spec in specs})
        if unknown:
            log_event(logging.WARNING, "handlers_without_endpoint_config", lambda_name=lambda_name, operations=unknown)

        ApplicationFactory._check_status_flags(lambda_name, specs, handlers)
        try:
            router = ApplicationFactory._router_for(specs, handlers)
        except (re.error, ValueError) as exc:
            log_event(
                logging.ERROR, "route_invalid", exc_info=True, lambda_name=lambda_name, error_type=type(exc).__name__
            )
            raise ConfigurationError() from exc
        log_event(
            logging.INFO,
            "application_initialized",
            lambda_name=lambda_name,
            routes=len(specs),
            endpoints_served=[spec.operation_id for spec in specs],
            endpoints_with_handler=sorted(spec.operation_id for spec in specs if spec.operation_id in handlers),
            duration_ms=elapsed_ms(started),
        )
        return Application(lambda_name, router)

    @classmethod
    def ensure_logging(cls) -> None:
        """Set up logging from its configuration file, once per container, before anything else logs.

        A failure falls back to the defaults and never stops the API.
        """
        if cls._logging_configured:
            return
        try:
            configure_logging(load_logging_settings())
        except Exception as exc:
            with contextlib.suppress(Exception):
                configure_logging()
            log_event(logging.WARNING, "logging_setup_failed", exc_info=True, error_type=type(exc).__name__)
        cls._logging_configured = True

    @staticmethod
    def _router_for(specs: tuple[EndpointSpec, ...], handlers: Mapping[str, Handler]) -> Router:
        """Build the router: one route per endpoint, each with its handler or the placeholder."""
        router = Router()
        for spec in specs:
            router.add(
                Route(
                    method=spec.method,
                    template=spec.template,
                    handler=ApplicationFactory._handler_for(spec, handlers),
                    operation_id=spec.operation_id,
                    allowed_query_params=spec.query_parameters,
                )
            )
        return router

    @staticmethod
    def _check_status_flags(lambda_name: str, specs: tuple[EndpointSpec, ...], handlers: Mapping[str, Handler]) -> None:
        """Log (without failing) when ``implemented`` in endpoints.yaml disagrees with the handlers this Lambda has.

        The file can be edited without a code change, so a wrong flag would otherwise make ``GET /endpoints`` say
        "available" for an endpoint that answers 501, or the reverse.
        """
        has_handler = set(handlers)
        missing = sorted(s.operation_id for s in specs if s.implemented and s.operation_id not in has_handler)
        extra = sorted(s.operation_id for s in specs if not s.implemented and s.operation_id in has_handler)
        if missing:
            log_event(
                logging.ERROR,
                "endpoint_marked_implemented_without_handler",
                lambda_name=lambda_name,
                operations=missing,
            )
        if extra:
            log_event(
                logging.WARNING,
                "handler_for_endpoint_marked_not_implemented",
                lambda_name=lambda_name,
                operations=extra,
            )

    @staticmethod
    def _handler_for(spec: EndpointSpec, handlers: Mapping[str, Handler]) -> Handler:
        return handlers.get(spec.operation_id) or not_available_handler(spec)
