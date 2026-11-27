"""Map public API versions to internal configuration versions."""

from __future__ import annotations

import logging
from collections.abc import Mapping

from .logging_config import log_event
from .normalization import normalize_name


class ApiVersionResolver:
    """Resolve the URL API version (``v2``) to a Config Store version.

    The map comes from ``api_versions`` in ``data_model.yaml``.
    """

    def __init__(self, api_versions: Mapping[str, int]) -> None:
        self._versions = {normalize_name(name): number for name, number in api_versions.items()}

    def resolve_config_version(self, api_version: str) -> int:
        """Return the config version for an API version, or raise ValueError."""
        normalized = normalize_name(api_version)
        if normalized not in self._versions:
            raise ValueError(f"Unsupported api_version: {api_version}")
        config_version = self._versions[normalized]
        log_event(logging.INFO, "api_version_resolved", api_version=api_version, config_version=config_version)
        return config_version
