"""A small, dependency-free router: match a request to a route, or raise 404 / 405."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from hrbi_api.api.path_template import compile_template, parameter_names, public_path
from hrbi_api.api.request import ApiRequest
from hrbi_api.api.response import ApiResponse
from hrbi_api.common.logging_config import log_event
from hrbi_api.models.errors import MethodNotAllowedError, RouteNotFoundError

Handler = Callable[[ApiRequest], ApiResponse]


@dataclass(frozen=True)
class Route:
    """One operation: method, path template, handler, and the query parameters it accepts."""

    method: str
    template: str
    handler: Handler
    operation_id: str
    allowed_query_params: frozenset[str] = field(default_factory=frozenset)
    pattern: re.Pattern[str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        """Compile the path template once."""
        object.__setattr__(self, "pattern", compile_template(self.template))

    @property
    def path_parameters(self) -> list[str]:
        """Return the path parameter names, in order."""
        return parameter_names(self.template)

    @property
    def public_path(self) -> str:
        """Return the template without regex constraints."""
        return public_path(self.template)


class Router:
    """Resolve a request to its route; unknown path is 404, known path with a wrong method is 405."""

    def __init__(self) -> None:
        self._routes: list[Route] = []

    def add(self, route: Route) -> None:
        """Register a route."""
        self._routes.append(route)

    @property
    def routes(self) -> tuple[Route, ...]:
        """Return the registered routes."""
        return tuple(self._routes)

    def resolve(self, request: ApiRequest) -> tuple[Route, dict[str, str]]:
        """Return the matching route and its path parameters."""
        allowed: set[str] = set()
        for route in self._routes:
            match = route.pattern.match(request.path)
            if match is None:
                continue
            if route.method == request.method:
                return route, match.groupdict()
            allowed.add(route.method)
        if allowed:
            methods = sorted(allowed)
            log_event(logging.INFO, "method_not_allowed", path=request.path, method=request.method, allowed=methods)
            raise MethodNotAllowedError(details={"allowed_methods": methods}, headers={"Allow": ", ".join(methods)})
        log_event(
            logging.INFO, "route_not_found", path=request.path, method=request.method, routes_checked=len(self._routes)
        )
        raise RouteNotFoundError
