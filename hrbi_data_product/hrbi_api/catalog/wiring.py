"""Build the catalog endpoints on first use, so ``GET /endpoints`` never depends on the database.

If the first build fails (missing settings or layer, unreachable database), only the data-product endpoints return an
error, and the next request tries again.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

from hrbi_api.api.request import ApiRequest
from hrbi_api.api.response import ApiResponse
from hrbi_api.api.router import Handler
from hrbi_api.catalog.controller import CatalogBindings, CatalogController
from hrbi_api.catalog.service import CatalogTableService
from hrbi_api.common.clock import elapsed_ms
from hrbi_api.common.logging_config import log_event
from hrbi_api.config.catalog_settings import CatalogSettings, load_catalog_settings
from hrbi_api.config.data_model import get_data_model
from hrbi_api.endpoints.registry import EndpointSpec, endpoint_for, get_caller_rules
from hrbi_api.models.errors import ApiError, ConfigurationError
from hrbi_api.repositories.config_repository import ConfigRepository
from hrbi_api.repositories.grant_repository import GrantRepository
from hrbi_api.repositories.interfaces import QueryRunner
from hrbi_api.repositories.service_account_repository import ServiceAccountRepository
from hrbi_api.services.entitlement_service import EntitlementService

# The operation ids join the handlers to the endpoints in endpoints.yaml; the parameter names are the path parameters
# of the schema route. This is the only place that names them.
OPERATION_LIST_PRODUCTS = "list_data_products"
OPERATION_GET_SCHEMA = "get_data_product_schema"
PRODUCT_PARAMETER = "data_product"
VERSION_PARAMETER = "api_version"


def check_schema_route() -> EndpointSpec:
    """Return the schema endpoint, after checking its path has the two parameters this code reads.

    The names are written in two places, here and in the path in endpoints.yaml. Checking them when the catalog is
    built turns a mismatch into one clear log line, instead of an error on the first request for a schema.
    """
    spec = endpoint_for(OPERATION_GET_SCHEMA)
    missing = [name for name in (PRODUCT_PARAMETER, VERSION_PARAMETER) if name not in spec.path_parameters]
    if missing:
        log_event(
            logging.ERROR,
            "endpoint_config_mismatch",
            outcome="error",
            schema_operation_id=spec.operation_id,
            schema_path=spec.path,
            missing_path_parameters=missing,
            found_path_parameters=spec.path_parameters,
            hint="the path in endpoints.yaml must contain these parameters, or the two constants in "
            "catalog/wiring.py must be changed to match",
        )
        raise ConfigurationError()
    return spec


def assemble_catalog_controller(connection: QueryRunner, settings: CatalogSettings) -> CatalogController:
    """Wire repositories, services and the controller around a query runner (the Postgres connection in production)."""
    schema_endpoint = check_schema_route()
    ttl = settings.cache_ttl_seconds
    model = get_data_model()
    grants = GrantRepository(
        connection,
        settings.tables.grant_table,
        ttl,
        column_aliases=model.column_aliases("grant"),
        statuses=model.statuses.grant,
    )
    configs = ConfigRepository(
        connection, settings.tables.config_table, ttl, column_aliases=model.column_aliases("config")
    )
    service_accounts = ServiceAccountRepository(
        connection,
        settings.tables.service_account_table,
        ttl,
        column_aliases=model.column_aliases("service_account"),
        statuses=model.statuses.service_account,
    )
    bindings = CatalogBindings(
        caller=get_caller_rules(),
        schema_interface=schema_endpoint.interface,
        product_parameter=PRODUCT_PARAMETER,
        version_parameter=VERSION_PARAMETER,
    )
    controller = CatalogController(
        EntitlementService(grants, configs, service_accounts, model),
        CatalogTableService(
            grants,
            configs,
            service_accounts,
            interface=endpoint_for(OPERATION_LIST_PRODUCTS).interface,
            data_model=model,
        ),
        bindings,
    )
    log_event(
        logging.INFO,
        "catalog_controller_assembled",
        list_interface=endpoint_for(OPERATION_LIST_PRODUCTS).interface,
        schema_interface=bindings.schema_interface,
        caller_parameter=bindings.caller.parameter,
    )
    return controller


def build_catalog_controller() -> CatalogController:
    """Production wiring: read the settings, then create the database connection manager and everything on top."""
    started = time.perf_counter()
    settings = load_catalog_settings()
    try:
        # Imported here, not at module level: these modules need the third-party packages of the dependencies layer.
        from hrbi_api.infrastructure.postgres_connection import PostgresConnectionManager
        from hrbi_api.infrastructure.secrets_provider import SecretsProvider
    except ImportError as exc:
        log_event(
            logging.ERROR,
            "third_party_packages_missing",
            outcome="error",
            missing_module=getattr(exc, "name", None),
            hint="attach the dependencies layer (pg8000) to this function",
        )
        raise ConfigurationError() from exc
    try:
        connection = PostgresConnectionManager(settings.database, SecretsProvider())
        controller = assemble_catalog_controller(connection, settings)
    except ApiError:
        raise
    except Exception as exc:
        log_event(logging.ERROR, "catalog_controller_build_failed", exc_info=True, error_type=type(exc).__name__)
        raise ConfigurationError() from exc
    log_event(
        logging.INFO,
        "catalog_controller_built",
        grant_table=settings.tables.grant_table,
        config_table=settings.tables.config_table,
        service_account_table=settings.tables.service_account_table,
        cache_ttl_seconds=settings.cache_ttl_seconds,
        duration_ms=elapsed_ms(started),
    )
    return controller


class CatalogHandlers:
    """The catalog endpoints' handlers, built on first use and cached after a successful build.

    A failed build is not cached, so a later request retries (for example after the layer or VPC is fixed).
    """

    def __init__(self, controller_factory: Callable[[], CatalogController] | None = None) -> None:
        self._controller_factory = controller_factory
        self._controller: CatalogController | None = None
        self._lock = threading.Lock()

    def _get_controller(self) -> CatalogController:
        if self._controller is None:
            with self._lock:
                if self._controller is None:
                    self._controller = (self._controller_factory or build_catalog_controller)()
        return self._controller

    def list_data_products(self, request: ApiRequest) -> ApiResponse:
        """Handle GET /data-products."""
        return self._get_controller().list_data_products(request)

    def get_data_product_schema(self, request: ApiRequest) -> ApiResponse:
        """Handle GET /data-products/{data_product}/{api_version}/schema."""
        return self._get_controller().get_schema(request)

    def as_mapping(self) -> dict[str, Handler]:
        """``operation_id -> handler``, the shape the application factory expects."""
        return {OPERATION_LIST_PRODUCTS: self.list_data_products, OPERATION_GET_SCHEMA: self.get_data_product_schema}
