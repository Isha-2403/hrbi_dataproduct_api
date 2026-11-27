"""Build the catalog listing from active grants and product configurations.

The listing decides only whether a consumer may see a product; the schema endpoint checks a grant's columns and filters.
"""

from __future__ import annotations

import logging
from datetime import datetime

from hrbi_api.catalog.models import AccessibleProductContext
from hrbi_api.common.clock import utc_now
from hrbi_api.common.logging_config import log_event
from hrbi_api.common.normalization import normalize_identifier, normalize_name
from hrbi_api.config.data_model import DataModel, get_data_model, matches
from hrbi_api.models.config import ConfigRecord
from hrbi_api.models.errors import AccountRevokedError, ApiError, InvalidRequestError, NoActiveGrantError
from hrbi_api.models.grant import GrantRecord
from hrbi_api.models.service_account import ServiceAccountRecord
from hrbi_api.repositories.interfaces import (
    ConfigRepositoryProtocol,
    GrantRepositoryProtocol,
    ServiceAccountRepositoryProtocol,
)

ACCOUNT_NOT_ACTIVE = "service_account_not_active"  # the skip reason that means the consumer's account is revoked


class CatalogTableService:
    """List the data products a consumer may discover; the interface and status words come from configuration."""

    def __init__(
        self,
        grant_repo: GrantRepositoryProtocol,
        config_repo: ConfigRepositoryProtocol,
        service_account_repo: ServiceAccountRepositoryProtocol,
        interface: str,
        data_model: DataModel | None = None,
    ) -> None:
        self.grant_repo = grant_repo
        self.config_repo = config_repo
        self.service_account_repo = service_account_repo
        self._interface = interface
        self._statuses = (data_model or get_data_model()).statuses

    def find_accessible_products(self, consumer_account: str) -> tuple[AccessibleProductContext, ...]:
        """Return the consumer's unique exploratory products, or raise why there are none."""
        started = utc_now()
        interface = self._interface
        skipped: list[dict[str, str]] = []  # grants that did not make the list, each with the reason
        try:
            if not normalize_identifier(consumer_account):
                raise InvalidRequestError("A consumer account is required.")
            products, serving_grants = self._collect_products(consumer_account, interface, skipped)
        except ApiError as exc:
            log_event(
                logging.WARNING,
                "catalog_listing_failed",
                operation="find_accessible_products",
                consumer_account=consumer_account,
                requested_interface=str(interface),
                outcome="error",
                error_code=exc.code,
                skipped_grants=skipped,
                latency_ms=int((utc_now() - started).total_seconds() * 1000),
            )
            raise
        log_event(
            logging.INFO,
            "catalog_listing_succeeded",
            operation="find_accessible_products",
            consumer_account=consumer_account,
            requested_interface=str(interface),
            outcome="success",
            product_count=len(products),
            data_products=[f"{product.data_product_name}/{product.api_version}" for product in products],
            grant_ids=sorted({grant.grant_id for grant in serving_grants}),
            service_accounts=sorted({grant.service_account for grant in serving_grants}),
            snowflake_roles=sorted({grant.snowflake_role for grant in serving_grants if grant.snowflake_role}),
            skipped_grants=skipped,
            latency_ms=int((utc_now() - started).total_seconds() * 1000),
        )
        return products

    def _unusable_reason(self, grant: GrantRecord, now: datetime) -> str | None:
        """Return why a grant cannot be offered right now, or None when it can."""
        if not matches(grant.status, self._statuses.grant.active):
            return "grant_not_active"
        if grant.effective_from and grant.effective_from > now:
            return "grant_not_effective_yet"
        if not grant.service_account:
            return "grant_has_no_service_account"
        return None

    def _usable_grants(self, grants: list[GrantRecord], skipped: list[dict[str, str]]) -> list[GrantRecord]:
        """Keep the grants that are active, in effect and name a service account; record why the others are not."""
        now = utc_now()
        usable = []
        for grant in grants:
            reason = self._unusable_reason(grant, now)
            if reason is None:
                usable.append(grant)
            else:
                skipped.append({"grant_id": grant.grant_id, "reason": reason})
                log_event(logging.INFO, "grant_skipped", grant_id=grant.grant_id, reason=reason)
        log_event(logging.INFO, "listing_candidates", grants=len(grants), usable=len(usable))
        return usable

    def _serving_config(
        self,
        grant: GrantRecord,
        service_account: ServiceAccountRecord | None,
        config: ConfigRecord | None,
        wanted_interface: str,
    ) -> ConfigRecord | str:
        """Return the product configuration when the grant can serve the listing, otherwise the reason it cannot."""
        if service_account is None:
            return "service_account_not_registered"
        if not matches(service_account.status, self._statuses.service_account.active):
            return ACCOUNT_NOT_ACTIVE
        if config is None or not config.is_active:
            return "product_config_missing_or_inactive"
        if wanted_interface not in {normalize_name(item) for item in grant.interfaces}:
            return "interface_not_on_grant"
        if wanted_interface not in {normalize_name(item) for item in config.interfaces}:
            return "interface_not_on_product_config"
        return config

    def _empty_listing_error(self, grants: list[GrantRecord], has_revoked_service_account: bool) -> ApiError:
        """Return the error that explains why the consumer has no products."""
        if has_revoked_service_account:
            return AccountRevokedError("Service account is not active.")
        has_active = any(matches(g.status, self._statuses.grant.active) for g in grants)
        has_pending = any(matches(g.status, self._statuses.grant.pending) for g in grants)
        if has_pending and not has_active:
            return NoActiveGrantError("Grant is not allocated yet; it is in pending state.")
        return NoActiveGrantError("No active grant found for the consumer account.")

    def _collect_products(
        self, consumer_account: str, interface: str, skipped: list[dict[str, str]]
    ) -> tuple[tuple[AccessibleProductContext, ...], list[GrantRecord]]:
        """Return the products and the grants that made each of them visible (kept for the audit log)."""
        grants = self.grant_repo.find_consumer_grants(consumer_account, interface)
        candidates = self._usable_grants(grants, skipped)

        # Two batched lookups replace one query per grant.
        service_accounts = self.service_account_repo.get_service_accounts(
            {grant.service_account for grant in candidates if grant.service_account}
        )
        configs = self.config_repo.get_active_configs(
            {(grant.data_product_name, grant.config_version) for grant in candidates}
        )

        products: dict[tuple[str, str], AccessibleProductContext] = {}
        serving_grants: list[GrantRecord] = []
        has_revoked_service_account = False
        wanted_interface = normalize_name(str(interface))
        for grant in candidates:
            outcome = self._serving_config(
                grant,
                service_accounts.get(normalize_name(grant.service_account)),
                configs.get((normalize_name(grant.data_product_name), grant.config_version)),
                wanted_interface,
            )
            if isinstance(outcome, str):
                has_revoked_service_account = has_revoked_service_account or outcome == ACCOUNT_NOT_ACTIVE
                skipped.append({"grant_id": grant.grant_id, "reason": outcome})
                log_event(logging.INFO, "grant_skipped", grant_id=grant.grant_id, reason=outcome)
                continue

            serving_grants.append(grant)
            products.setdefault(
                (grant.data_product_name, grant.api_version),
                AccessibleProductContext(
                    data_product_name=grant.data_product_name,
                    api_version=grant.api_version,
                    config_version=grant.config_version,
                    display_name=outcome.display_name,
                    description=outcome.description,
                    interfaces=list(grant.interfaces),
                ),
            )

        if not products:
            raise self._empty_listing_error(grants, has_revoked_service_account)
        return tuple(sorted(products.values(), key=lambda product: product.data_product_name)), serving_grants
