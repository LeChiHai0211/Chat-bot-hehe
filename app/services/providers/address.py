"""Address validation provider interface separating format, normalization, geocoding, and serviceability."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from app.services.providers.base import ProviderCapabilities
from app.services.validators import validate_address


@dataclass(frozen=True)
class AddressCapabilities(ProviderCapabilities):
    """Explicit separation of address provider capabilities (§9.2)."""

    supports_format_validation: bool = False
    supports_normalization: bool = False
    supports_geocoding: bool = False
    supports_serviceability: bool = False


@dataclass(frozen=True)
class AddressValidationResult:
    """Normalized response from an AddressValidatorProvider."""

    is_valid: bool
    normalized: str
    error: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    serviceable: bool | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class AddressValidatorProvider(ABC):
    """Abstract interface for address validation/normalization/geocoding/serviceability."""

    @property
    @abstractmethod
    def capabilities(self) -> AddressCapabilities:
        """Return what address operations this provider supports."""

    @abstractmethod
    def validate(self, address: str) -> AddressValidationResult:
        """Validate (and optionally normalize/geocode/check serviceability) an address."""


class OfflineVNAddressValidatorProvider(AddressValidatorProvider):
    """Zero-cost offline Vietnamese administrative division validator."""

    def __init__(self) -> None:
        self._caps = AddressCapabilities(
            provider_name="offline_vn",
            is_paid=False,
            requires_network=False,
            supports_format_validation=True,
            supports_normalization=True,
            supports_geocoding=False,
            supports_serviceability=False,
            notes="Offline 63+34 VN administrative divisions catalog; no geocoding or shipping check.",
        )

    @property
    def capabilities(self) -> AddressCapabilities:
        return self._caps

    def validate(self, address: str) -> AddressValidationResult:
        res = validate_address(address)
        parts = [p for p in (res.ward, res.district, res.province) if p]
        normalized = ", ".join(parts) if parts else address.strip()
        return AddressValidationResult(
            is_valid=res.is_valid,
            normalized=normalized,
            error=res.error,
            metadata={
                "province": res.province,
                "district": res.district,
                "ward": res.ward,
                "is_international": res.is_international,
            },
        )
