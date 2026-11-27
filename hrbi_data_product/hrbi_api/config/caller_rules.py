"""How the caller is identified (until authentication is added). The values come from ``endpoints.yaml``."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CallerRules:
    """A query parameter that names the caller, and what it may contain."""

    parameter: str
    max_length: int
    reject_control_characters: bool
