"""``GET /endpoints``: list the endpoints of the API, generated from endpoints.yaml."""

from __future__ import annotations

import logging
from collections.abc import Sequence

from hrbi_api.api.request import ApiRequest
from hrbi_api.api.response import ApiResponse, ok
from hrbi_api.common.logging_config import log_event
from hrbi_api.endpoints.registry import EndpointSpec, EndpointStatuses, get_endpoints, get_statuses


class DiscoveryController:
    """Describe the endpoints in the registry; a new registry entry appears automatically."""

    def __init__(self, endpoints: Sequence[EndpointSpec], statuses: EndpointStatuses) -> None:
        self._endpoints = tuple(endpoints)
        self._statuses = statuses

    def list_endpoints(self, request: ApiRequest) -> ApiResponse:
        """Return the listed endpoints with their method, path, parameters, interface and status.

        ``/endpoints`` itself is not included in its response (``listed: false`` in endpoints.yaml).
        """
        return ok(
            [
                {
                    "method": spec.method,
                    "path": spec.path,
                    "summary": spec.summary,
                    "description": spec.description,
                    "operation_id": spec.operation_id,
                    "interface": str(spec.interface),
                    "status": self._statuses.available if spec.implemented else self._statuses.not_implemented,
                    "path_parameters": spec.path_parameters,
                    "query_parameters": sorted(spec.query_parameters),
                }
                for spec in self._endpoints
                if spec.listed
            ]
        )


def list_endpoints(request: ApiRequest) -> ApiResponse:
    """Handle ``GET /endpoints``: list every listed endpoint from endpoints.yaml."""
    response = DiscoveryController(get_endpoints(), get_statuses()).list_endpoints(request)
    log_event(
        logging.INFO, "endpoints_listed", endpoint_count=len(response.body) if isinstance(response.body, list) else None
    )
    return response
