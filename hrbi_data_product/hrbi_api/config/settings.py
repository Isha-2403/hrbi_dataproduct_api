"""Runtime settings read from Lambda environment variables."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

from hrbi_api.common.logging_config import DEFAULT_LOG_LEVEL

ENV_PREFIX = "HRBI_"


@dataclass(frozen=True)
class Settings:
    """Settings shared by all three Lambdas."""

    log_level: str = DEFAULT_LOG_LEVEL


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Build settings from the environment (``HRBI_LOG_LEVEL``, default ``INFO``)."""
    source = os.environ if env is None else env
    return Settings(log_level=(source.get(f"{ENV_PREFIX}LOG_LEVEL") or DEFAULT_LOG_LEVEL).strip().upper())
