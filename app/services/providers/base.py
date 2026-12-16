"""Base capability models for pluggable providers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ProviderCapabilities:
    """Base metadata describing what a provider implementation actually supports."""

    provider_name: str
    is_paid: bool = False
    requires_network: bool = False
    notes: str = ""
    extra: dict[str, Any] = field(default_factory=dict)
