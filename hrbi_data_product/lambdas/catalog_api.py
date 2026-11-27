"""Catalog API Lambda: the discovery, product listing and schema endpoints.

Handler setting: ``lambdas.catalog_api.lambda_handler``.
"""

import functools
from typing import Any

from hrbi_api.api.router import Handler
from hrbi_api.catalog.wiring import CatalogHandlers
from hrbi_api.endpoints.discovery import list_endpoints
from hrbi_api.endpoints.registry import discovery_operation_id
from hrbi_api.entrypoint import invoke

LAMBDA_NAME = __name__.rpartition(".")[2]  # the module name, which endpoints.yaml lists under "lambdas"


@functools.cache
def handlers() -> dict[str, Handler]:
    """Map each operation id to its handler.

    Built on the first request, not at import: the discovery operation id comes from endpoints.yaml, and a problem
    reading that file must be answered as JSON by ``invoke`` rather than stop the Lambda from starting. The database
    is only used on the first data-product call.
    """
    return {discovery_operation_id(): list_endpoints, **CatalogHandlers().as_mapping()}


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """AWS Lambda entry point: delegate to the shared engine through the application factory."""
    return invoke(LAMBDA_NAME, handlers, event, context)
