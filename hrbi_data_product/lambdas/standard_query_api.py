"""Standard Query API Lambda. Handler setting: ``lambdas.standard_query_api.lambda_handler``."""

from typing import Any

from hrbi_api.api.router import Handler
from hrbi_api.entrypoint import invoke

LAMBDA_NAME = __name__.rpartition(".")[2]  # the module name, which endpoints.yaml lists under "lambdas"

# Maps an endpoint's operation_id to its handler function. Empty: every endpoint here answers 501 not_implemented.
HANDLERS: dict[str, Handler] = {}


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """AWS Lambda entry point: delegate to the shared engine through the application factory."""
    return invoke(LAMBDA_NAME, HANDLERS, event, context)
