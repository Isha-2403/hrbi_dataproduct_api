"""Normalize identifiers and names for consistent matching."""

from __future__ import annotations


def normalize_identifier(value: str | None) -> str:
    """Trim surrounding whitespace from an identifier, preserving its case."""
    if value is None:
        return ""
    return str(value).strip()


def normalize_name(value: str | None) -> str:
    """Trim and lowercase a name for case-insensitive comparisons."""
    return normalize_identifier(value).lower()
