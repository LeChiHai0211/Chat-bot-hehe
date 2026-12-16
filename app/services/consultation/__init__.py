"""Customer consultation intelligence services (Stage 1 Knowledge Catalog & Stage 2 Product Understanding)."""

from app.services.consultation.context_manager import ConversationContextManager
from app.services.consultation.decision_engine import (
    ConsultationDecision,
    DecisionResult,
    ResponseDecisionEngine,
)
from app.services.consultation.handoff_service import HandoffService, VALID_HANDOFF_STATUSES
from app.services.consultation.knowledge_catalog import (
    BRAND_DISPLAY_NAME,
    BRAND_SAMPLE_GREETING,
    KnowledgeCatalogService,
)
from app.services.consultation.product_understanding import (
    AliasMatcher,
    AttributeMatcher,
    ExtractedProductEntities,
    ProductCandidate,
    ProductContextResolver,
    ProductDisambiguator,
    ProductEntityExtractor,
    ProductUnderstandingResult,
    ProductUnderstandingService,
)

__all__ = [
    "AliasMatcher",
    "AttributeMatcher",
    "BRAND_DISPLAY_NAME",
    "BRAND_SAMPLE_GREETING",
    "ConsultationDecision",
    "ConversationContextManager",
    "DecisionResult",
    "ExtractedProductEntities",
    "HandoffService",
    "KnowledgeCatalogService",
    "ProductCandidate",
    "ProductContextResolver",
    "ProductDisambiguator",
    "ProductEntityExtractor",
    "ProductUnderstandingResult",
    "ProductUnderstandingService",
    "ResponseDecisionEngine",
    "VALID_HANDOFF_STATUSES",
]
