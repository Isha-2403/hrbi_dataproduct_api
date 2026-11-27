"""Build the schema payload from grant and configuration metadata."""

from __future__ import annotations

import logging

from hrbi_api.catalog.models import DataProductSchemaResponse, SchemaColumn, SharedFilter
from hrbi_api.common.logging_config import log_event
from hrbi_api.common.normalization import normalize_name
from hrbi_api.models.config import ConfigFieldDefinition, ConfigRecord
from hrbi_api.models.entitlement import Authorization


def _columns(fields: list[ConfigFieldDefinition]) -> list[SchemaColumn]:
    """Only selectable fields are offered as columns."""
    return [SchemaColumn(name=field.name, type=field.type) for field in fields if field.selectable]


def _shared_filters(fields: list[ConfigFieldDefinition]) -> list[SharedFilter]:
    """Return the shared filters: a field needs at least one operator to be filterable."""
    return [
        SharedFilter(field=field.name, operators=list(field.filter_ops))
        for field in fields
        if field.shared_filter and field.filter_ops
    ]


def _granted_interfaces(authorization: Authorization) -> list[str]:
    """Return the interfaces the grant approves that the product configuration also supports."""
    supported = {normalize_name(name) for name in authorization.config.interfaces}
    return [name for name in authorization.entitlement.approved_interfaces if normalize_name(name) in supported]


def build_authorized_schema(authorization: Authorization) -> DataProductSchemaResponse:
    """Return only what the grant approves; columns the caller cannot access are omitted."""
    config_fields = {normalize_name(field.name): field for field in authorization.config.fields}
    approved_fields = [
        config_fields[normalize_name(column)]
        for column in authorization.entitlement.approved_columns
        if normalize_name(column) in config_fields
    ]
    schema = DataProductSchemaResponse(
        data_product=authorization.entitlement.data_product_name,
        api_version=authorization.entitlement.api_version,
        config_version=authorization.entitlement.config_version,
        columns=_columns(approved_fields),
        shared_filters=_shared_filters(approved_fields),
        base_filters=list(authorization.entitlement.base_filters),
        interfaces=_granted_interfaces(authorization),
        bulk_formats=list(authorization.entitlement.bulk_formats),
        max_records_per_page=authorization.config.max_records_per_page,
    )
    log_event(
        logging.INFO,
        "authorized_schema_built",
        product_columns=len(config_fields),
        granted_columns=len(authorization.entitlement.approved_columns),
        offered_columns=len(schema.columns),  # granted columns that are also selectable
        shared_filters=len(schema.shared_filters),
        base_filters=len(schema.base_filters),
        interfaces=schema.interfaces,
    )
    return schema


def build_public_schema(config: ConfigRecord, api_version: str) -> DataProductSchemaResponse:
    """Return the full product schema with no grant-specific base filters or bulk formats."""
    return DataProductSchemaResponse(
        data_product=config.data_product_name,
        api_version=api_version,
        config_version=config.config_version,
        columns=_columns(list(config.fields)),
        shared_filters=_shared_filters(list(config.fields)),
        base_filters=[],
        interfaces=list(config.interfaces),
        bulk_formats=[],
        max_records_per_page=config.max_records_per_page,
    )
