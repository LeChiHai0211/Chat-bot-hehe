"""Provider interfaces and capability contracts for local-first & enterprise extensibility."""

from app.services.providers.address import (
    AddressCapabilities,
    AddressValidationResult,
    AddressValidatorProvider,
    OfflineVNAddressValidatorProvider,
)
from app.services.providers.base import ProviderCapabilities
from app.services.providers.embedding import (
    EmbeddingCapabilities,
    EmbeddingProvider,
    HuggingFaceEmbeddingProvider,
)
from app.services.providers.llm import (
    GroqLLMProvider,
    LLMCapabilities,
    LLMProvider,
    OpenAICompatibleLLMProvider,
)
from app.services.providers.order_sink import (
    GoogleSheetOrderSink,
    OrderDeliveryResult,
    OrderSink,
    OrderSinkCapabilities,
    WebhookOrderSink,
)

__all__ = [
    "AddressCapabilities",
    "AddressValidationResult",
    "AddressValidatorProvider",
    "EmbeddingCapabilities",
    "EmbeddingProvider",
    "GoogleSheetOrderSink",
    "GroqLLMProvider",
    "HuggingFaceEmbeddingProvider",
    "LLMCapabilities",
    "LLMProvider",
    "OfflineVNAddressValidatorProvider",
    "OpenAICompatibleLLMProvider",
    "OrderDeliveryResult",
    "OrderSink",
    "OrderSinkCapabilities",
    "ProviderCapabilities",
    "WebhookOrderSink",
]
