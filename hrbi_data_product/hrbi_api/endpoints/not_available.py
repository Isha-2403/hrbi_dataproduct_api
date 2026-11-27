"""The placeholder handler for endpoints that are declared but not built yet. It does nothing."""

from __future__ import annotations

from hrbi_api.api.request import ApiRequest
from hrbi_api.api.response import ApiResponse
from hrbi_api.api.router import Handler
from hrbi_api.endpoints.registry import EndpointSpec
from hrbi_api.models.errors import NotAvailableEndpointError


def not_available_handler(spec: EndpointSpec) -> Handler:
    """Return a handler that answers ``501 not_available`` and performs no work."""

    def handler(request: ApiRequest) -> ApiResponse:
        raise NotAvailableEndpointError(details={"operation_id": spec.operation_id, "interface": str(spec.interface)})

    return handler
