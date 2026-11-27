"""Authorize consumer access by validating grants, configs, and service accounts."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from hrbi_api.common.clock import utc_now
from hrbi_api.common.logging_config import log_event
from hrbi_api.common.normalization import normalize_identifier, normalize_name
from hrbi_api.common.version_resolver import ApiVersionResolver
from hrbi_api.config.data_model import DataModel, get_data_model, matches
from hrbi_api.models.config import ConfigRecord
from hrbi_api.models.entitlement import Authorization, EntitlementContext
from hrbi_api.models.errors import (
    AccountRevokedError,
    ApiError,
    ConfigurationError,
    InvalidColumnError,
    InvalidFilterError,
    InvalidInterfaceError,
    InvalidRequestError,
    NoActiveGrantError,
    UnknownApiVersionError,
    UnknownDataProductError,
)
from hrbi_api.models.grant import GrantRecord
from hrbi_api.repositories.interfaces import (
    ConfigRepositoryProtocol,
    GrantRepositoryProtocol,
    ServiceAccountRepositoryProtocol,
)


class EntitlementService:
    """Resolve the one ACTIVE grant that covers a request and validate it end to end."""

    def __init__(
        self,
        grant_repo: GrantRepositoryProtocol,
        config_repo: ConfigRepositoryProtocol,
        service_account_repo: ServiceAccountRepositoryProtocol,
        data_model: DataModel | None = None,
    ) -> None:
        self.grant_repo = grant_repo
        self.config_repo = config_repo
        self.service_account_repo = service_account_repo
        model = data_model or get_data_model()  # statuses, interface names and versions come from data_model.yaml
        self._statuses = model.statuses
        self._grant_interfaces = frozenset(normalize_name(name) for name in model.grant_interfaces)
        self._bulk_interface = normalize_name(model.bulk_interface)
        self._versions = ApiVersionResolver(model.api_versions)

    # ------------------------------------------------------------------ public API
    def authorize(
        self, consumer_account: str, data_product_name: str, api_version: str, requested_interface: str
    ) -> Authorization:
        """Validate a request and return the authorized grant details together with the product configuration."""
        entitlement, config = self._authorize(consumer_account, data_product_name, api_version, requested_interface)
        return Authorization(entitlement=entitlement, config=config)

    def get_product_schema_config(self, data_product_name: str, api_version: str) -> ConfigRecord:
        """Return the active config for a product version, without consumer grant filtering."""
        started = utc_now()
        try:
            if not normalize_identifier(data_product_name):
                raise InvalidRequestError("A data product name is required.")
            config = self._require_product_config(data_product_name, api_version)
        except ApiError as exc:
            log_event(
                logging.WARNING,
                "public_schema_lookup_failed",
                operation="get_product_schema",
                data_product_name=data_product_name,
                api_version=api_version,
                outcome="error",
                error_code=exc.code,
                latency_ms=self._elapsed_ms(started),
            )
            raise
        log_event(
            logging.INFO,
            "public_schema_retrieved",
            operation="get_product_schema",
            data_product_name=data_product_name,
            api_version=api_version,
            outcome="success",
            latency_ms=self._elapsed_ms(started),
        )
        return config

    # ---------------------------------------------------------------- authorization
    def _authorize(
        self, consumer_account: str, data_product_name: str, api_version: str, requested_interface: str
    ) -> tuple[EntitlementContext, ConfigRecord]:
        started = utc_now()
        grant: GrantRecord | None = None  # set once a grant is found, so a later failure can still be audited with it
        stage = "inputs"  # the check in progress; a failure log names it
        try:
            self._step(stage, data_product_name=data_product_name, api_version=api_version)
            self._validate_required_inputs(consumer_account, data_product_name, api_version, requested_interface)
            stage = "product_config"
            self._step(stage)
            # Validate the product and version first, so an unknown one is a 404, not a 403.
            config = self._require_product_config(data_product_name, api_version)
            config_version = self._resolve_version(api_version)

            stage = "grant_lookup"
            self._step(stage, config_version=config_version)
            matching = self.grant_repo.find_matching_grants(
                consumer_account=consumer_account,
                data_product_name=data_product_name,
                config_version=config_version,
                api_version=api_version,
                requested_interface=requested_interface,
            )
            if not matching:
                raise NoActiveGrantError("No active grant found for the request.")
            if len(matching) > 1:
                raise ConfigurationError("Multiple active grants match the same request.")
            grant = matching[0]

            stage = "grant_checks"
            self._step(stage, grant_id=grant.grant_id, grant_count=len(matching))
            service_account_name = self._validate_grant(grant, config_version, requested_interface)
            self._validate_config(grant, config, requested_interface)
            stage = "service_account"
            self._step(stage, grant_id=grant.grant_id, service_account=service_account_name)
            service_account = self.service_account_repo.get_service_account(service_account_name)
            if service_account is None:
                raise ConfigurationError("Service account record missing for the grant.")
            if not matches(service_account.status, self._statuses.service_account.active):
                raise AccountRevokedError("Service account is not active.")
            stage = "grant_columns_and_filters"
            self._step(stage, grant_id=grant.grant_id)
            self._validate_metadata(grant, config)

            entitlement = EntitlementContext(
                grant_id=grant.grant_id,
                consumer_account=grant.consumer_account,
                data_product_name=grant.data_product_name,
                config_version=grant.config_version,
                api_version=grant.api_version,
                requested_interface=str(requested_interface),
                approved_columns=grant.columns,
                base_filters=grant.base_filters,
                approved_interfaces=grant.interfaces,
                bulk_formats=grant.bulk_formats,
                service_account_name=grant.service_account,
                snowflake_role=grant.snowflake_role,
            )
        except ApiError as exc:
            log_event(
                logging.WARNING,
                "authorization_failed",
                operation="authorize",
                consumer_account=consumer_account,
                data_product_name=data_product_name,
                api_version=api_version,
                requested_interface=str(requested_interface),
                **self._audit_fields(grant),
                outcome="error",
                error_code=exc.code,
                failed_at=stage,
                latency_ms=self._elapsed_ms(started),
            )
            raise
        log_event(
            logging.INFO,
            "authorized",
            operation="authorize",
            consumer_account=consumer_account,
            data_product_name=data_product_name,
            api_version=api_version,
            requested_interface=str(requested_interface),
            **self._audit_fields(grant),
            outcome="success",
            latency_ms=self._elapsed_ms(started),
        )
        return entitlement, config

    @staticmethod
    def _audit_fields(grant: GrantRecord | None) -> dict[str, Any]:
        """Return who and what a request ran as: grant, service account, role, columns and filter fields.

        Filter values are left out on purpose: they can hold personal data.
        """
        if grant is None:
            return {}
        return {
            "grant_id": grant.grant_id,
            "service_account": grant.service_account,
            "snowflake_role": grant.snowflake_role,
            "config_version": grant.config_version,
            "columns": list(grant.columns),
            "base_filter_fields": [str(base.get("field")) for base in grant.base_filters],
        }

    def _require_product_config(self, data_product_name: str, api_version: str) -> ConfigRecord:
        config_version = self._resolve_version(api_version)
        config = self.config_repo.get_active_config(data_product_name, config_version)
        if config is None:
            raise UnknownDataProductError(
                f"No active configuration found for data product: {data_product_name}",
                {"data_product": data_product_name, "api_version": api_version},
            )
        return config

    # ------------------------------------------------------------------ validation
    @staticmethod
    def _step(stage: str, **details: Any) -> None:
        """Log that a check is starting; the last step logged before a failure is where the request stopped."""
        log_event(logging.INFO, "authorization_step", stage=stage, **details)

    @staticmethod
    def _elapsed_ms(started: datetime) -> int:
        return int((utc_now() - started).total_seconds() * 1000)

    def _validate_required_inputs(
        self, consumer_account: str, data_product_name: str, api_version: str, requested_interface: str
    ) -> None:
        """Defensive checks: the controller has already validated what comes from the request."""
        if not normalize_identifier(consumer_account):
            raise InvalidRequestError("A consumer account is required.")
        if not normalize_identifier(data_product_name):
            raise InvalidRequestError("A data product name is required.")
        if not normalize_identifier(api_version):
            raise InvalidRequestError("An API version is required.")
        if not normalize_identifier(str(requested_interface)):
            raise InvalidRequestError("A requested interface is required.")
        if normalize_name(str(requested_interface)) not in self._grant_interfaces:
            raise InvalidInterfaceError(
                f"Unsupported requested interface: {requested_interface}",
                {"supported_interfaces": sorted(self._grant_interfaces)},
            )

    def _resolve_version(self, api_version: str) -> int:
        try:
            return self._versions.resolve_config_version(api_version)
        except ValueError as exc:
            raise UnknownApiVersionError(
                f"Unsupported api_version: {api_version}", {"api_version": api_version}
            ) from exc

    def _validate_grant(self, grant: GrantRecord, config_version: int, requested_interface: str) -> str:
        """Validate the grant and return its service account name."""
        if not matches(grant.status, self._statuses.grant.active):
            raise NoActiveGrantError("Grant is not active.")
        if grant.config_version != config_version:
            raise ConfigurationError("Grant config version does not match API version resolution.")
        if not grant.service_account:
            raise ConfigurationError("Grant service account is missing.")
        if not grant.snowflake_role:
            raise ConfigurationError("Grant Snowflake role is missing.")
        if grant.effective_from and grant.effective_from > utc_now():
            raise NoActiveGrantError("Grant effective_from is in the future.")
        if normalize_name(str(requested_interface)) not in {normalize_name(item) for item in grant.interfaces}:
            raise NoActiveGrantError("Requested interface is not approved on the grant.")
        return grant.service_account

    @staticmethod
    def _validate_config(grant: GrantRecord, config: ConfigRecord, requested_interface: str) -> None:
        if normalize_name(grant.data_product_name) != normalize_name(config.data_product_name):
            raise ConfigurationError("Grant data_product_name mismatch.")
        if grant.config_version != config.config_version:
            raise ConfigurationError("Grant config_version mismatch.")
        if not config.is_active:
            raise ConfigurationError("Config row is not active.")
        if normalize_name(str(requested_interface)) not in {normalize_name(item) for item in config.interfaces}:
            raise ConfigurationError("Requested interface is not enabled on the data product configuration.")

    def _validate_metadata(self, grant: GrantRecord, config: ConfigRecord) -> None:
        config_names = {normalize_name(item.name) for item in config.fields}
        for column in grant.columns:
            if normalize_name(column) not in config_names:
                raise InvalidColumnError(
                    f"The column '{column}' is not available for this data product.", {"column": column}
                )
        for base in grant.base_filters:
            field_name, op, value = base.get("field"), base.get("op"), base.get("value")
            if not field_name or not op or value is None:
                raise ConfigurationError("Base filter is missing required field/op/value.")
            if normalize_name(field_name) not in config_names:
                raise InvalidFilterError(
                    f"The filter field '{field_name}' is not available for this data product.",
                    {"field": str(field_name)},
                )
        config_interfaces = {normalize_name(item) for item in config.interfaces}
        for interface in grant.interfaces:
            if normalize_name(interface) not in config_interfaces:
                raise ConfigurationError(f"Grant interface not found: {interface}")
        grant_interfaces = {normalize_name(item) for item in grant.interfaces}
        if self._bulk_interface not in grant_interfaces and grant.bulk_formats:
            raise ConfigurationError("bulk_formats must be empty when the bulk interface is not approved.")
