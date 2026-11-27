"""Catalog endpoints: list the caller's data products and return a product schema."""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass

from hrbi_api.api.request import ApiRequest
from hrbi_api.api.response import ApiResponse, ok
from hrbi_api.catalog.schema_mapper import build_authorized_schema, build_public_schema
from hrbi_api.catalog.service import CatalogTableService
from hrbi_api.common.logging_config import log_event
from hrbi_api.config.caller_rules import CallerRules
from hrbi_api.models.errors import ConfigurationError, InvalidRequestError
from hrbi_api.services.entitlement_service import EntitlementService


@dataclass(frozen=True)
class CatalogBindings:
    """What ties the controller to the configuration files. The wiring fills it in; the class writes none of it.

    ``caller`` and ``schema_interface`` come from ``endpoints.yaml``. The two parameter names are the path parameters
    of the schema route, as written in that file's path.
    """

    caller: CallerRules
    schema_interface: str
    product_parameter: str
    version_parameter: str


def _has_control_characters(value: str) -> bool:
    """Return True when the value contains an ASCII control character (line break, tab, ...)."""
    return any(ord(char) < 32 for char in value)


class CatalogController:
    """Handle the catalog endpoints: list the caller's data products and return a product schema."""

    def __init__(
        self,
        entitlement_service: EntitlementService,
        catalog_table_service: CatalogTableService,
        bindings: CatalogBindings,
    ) -> None:
        self._entitlements = entitlement_service
        self._catalog = catalog_table_service
        self._bindings = bindings

    @staticmethod
    def _path_parameter(request: ApiRequest, name: str) -> str:
        """Return a path parameter of the route, or report a configuration error if the route does not define it."""
        try:
            return request.path_params[name]
        except KeyError as exc:
            log_event(
                logging.ERROR, "path_parameter_missing", parameter=name, route_parameters=sorted(request.path_params)
            )
            raise ConfigurationError() from exc

    def _optional_consumer_account(self, request: ApiRequest) -> str | None:
        """Return the validated caller query parameter, or None when it is absent or blank."""
        rules = self._bindings.caller
        value = (request.query.get(rules.parameter) or "").strip()
        if not value:
            log_event(logging.INFO, "caller_not_given", parameter=rules.parameter)
            return None
        if len(value) > rules.max_length or (rules.reject_control_characters and _has_control_characters(value)):
            log_event(
                logging.INFO,
                "caller_value_rejected",
                parameter=rules.parameter,
                length=len(value),
                max_length=rules.max_length,
                has_control_characters=_has_control_characters(value),
            )
            raise InvalidRequestError(
                f"{rules.parameter} is not a valid account identifier", {"parameter": rules.parameter}
            )
        return value

    def _required_consumer_account(self, request: ApiRequest) -> str:
        """Return the validated caller query parameter, or raise 400 when it is missing."""
        value = self._optional_consumer_account(request)
        if value is None:
            parameter = self._bindings.caller.parameter
            raise InvalidRequestError(f"{parameter} is required", {"parameter": parameter})
        return value

    def list_data_products(self, request: ApiRequest) -> ApiResponse:
        """GET /data-products?consumer_account=... — products the consumer holds an ACTIVE grant for."""
        consumer_account = self._required_consumer_account(request)
        products = self._catalog.find_accessible_products(consumer_account)
        log_event(logging.INFO, "product_list_built", consumer_account=consumer_account, product_count=len(products))
        return ok([asdict(product) for product in products])

    def get_schema(self, request: ApiRequest) -> ApiResponse:
        """GET /data-products/{data_product}/{api_version}/schema[?consumer_account=...].

        With ``consumer_account`` the caller's grant is enforced and only granted columns
        are returned. Without it, the full product schema is returned (no grant-specific data).
        """
        data_product = self._path_parameter(request, self._bindings.product_parameter)
        api_version = self._path_parameter(request, self._bindings.version_parameter)
        consumer_account = self._optional_consumer_account(request)
        log_event(
            logging.INFO,
            "schema_requested",
            data_product_name=data_product,
            api_version=api_version,
            with_consumer=consumer_account is not None,
        )
        if consumer_account is None:
            config = self._entitlements.get_product_schema_config(data_product, api_version)
            schema = build_public_schema(config, api_version)
            log_event(
                logging.INFO,
                "public_schema_built",
                data_product_name=data_product,
                columns=len(schema.columns),
                shared_filters=len(schema.shared_filters),
            )
            return ok(asdict(schema))
        authorization = self._entitlements.authorize(
            consumer_account, data_product, api_version, self._bindings.schema_interface
        )
        schema = build_authorized_schema(authorization)
        log_event(
            logging.INFO,
            "catalog_schema_returned",
            operation="get_schema",
            consumer_account=consumer_account,
            data_product_name=schema.data_product,
            api_version=schema.api_version,
            grant_id=authorization.entitlement.grant_id,
            service_account=authorization.entitlement.service_account_name,
            snowflake_role=authorization.entitlement.snowflake_role,
            columns=[column.name for column in schema.columns],
            shared_filter_fields=[item.field for item in schema.shared_filters],
            interfaces=schema.interfaces,
            outcome="success",
        )
        return ok(asdict(schema))
