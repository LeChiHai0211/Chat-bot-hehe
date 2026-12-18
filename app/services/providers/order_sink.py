"""Order sink provider interface and adapters for Google Sheets and Webhooks."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from app.services.providers.base import ProviderCapabilities


@dataclass(frozen=True)
class OrderSinkCapabilities(ProviderCapabilities):
    """Explicit capabilities for an external order destination."""

    destination_name: str = ""
    supports_idempotency: bool = False
    supports_lookup: bool = False


@dataclass(frozen=True)
class OrderDeliveryResult:
    """Outcome of delivering an order event to an external sink."""

    success: bool
    retryable: bool = True
    external_ref: str | None = None
    error: str | None = None
    already_delivered: bool = False


class OrderSink(ABC):
    """Abstract destination for transactional order outbox delivery."""

    @property
    @abstractmethod
    def capabilities(self) -> OrderSinkCapabilities:
        """Return capabilities for this order destination."""

    @abstractmethod
    def send_order(
        self,
        order_payload: dict[str, Any],
        *,
        idempotency_key: str,
    ) -> OrderDeliveryResult:
        """Deliver an order to the external destination."""

    def check_order_exists(self, order_id: str) -> bool | None:
        """Return True/False if lookup is supported, or None when unsupported."""
        return None


class GoogleSheetOrderSink(OrderSink):
    """Google Sheets order sink (full outbox/idempotency wiring completed in Stage 4)."""

    def __init__(self, *, sheet_id: str, credentials_path: str, supports_order_id_col: bool = True) -> None:
        self._sheet_id = sheet_id
        self._credentials_path = credentials_path
        self._caps = OrderSinkCapabilities(
            provider_name="google_sheet",
            destination_name="google_sheet",
            is_paid=False,
            requires_network=True,
            supports_idempotency=supports_order_id_col,
            supports_lookup=supports_order_id_col,
            notes="Requires MaDonHang (order_id) column on DonHang tab for lookup-based deduplication.",
        )

    @property
    def capabilities(self) -> OrderSinkCapabilities:
        return self._caps

    def send_order(
        self,
        order_payload: dict[str, Any],
        *,
        idempotency_key: str,
    ) -> OrderDeliveryResult:
        raise NotImplementedError("GoogleSheetOrderSink delivery is wired in Stage 4.")


class WebhookOrderSink(OrderSink):
    """HTTP Webhook order sink with Idempotency-Key header support."""

    def __init__(self, *, webhook_url: str, webhook_secret: str = "", timeout_seconds: float = 10.0) -> None:
        self._webhook_url = webhook_url
        self._webhook_secret = webhook_secret
        self._timeout_seconds = timeout_seconds
        self._caps = OrderSinkCapabilities(
            provider_name="webhook",
            destination_name="webhook",
            is_paid=False,
            requires_network=True,
            supports_idempotency=True,
            supports_lookup=False,
            notes="Sends Idempotency-Key header; receiver must deduplicate on its side.",
        )

    @property
    def capabilities(self) -> OrderSinkCapabilities:
        return self._caps

    def send_order(
        self,
        order_payload: dict[str, Any],
        *,
        idempotency_key: str,
    ) -> OrderDeliveryResult:
        raise NotImplementedError("WebhookOrderSink delivery is wired in Stage 4.")
