"""Stage 4 ResponseDecisionEngine: separates consultation decisions & anti-fabrication guardrails from LLM phrasing."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any, Literal

from app.services.consultation.knowledge_catalog import BRAND_DISPLAY_NAME, KnowledgeCatalogService
from app.services.consultation.product_understanding import ProductCandidate, ProductUnderstandingResult
from app.services.rag_service import strip_vietnamese_accents

ConsultationDecision = Literal["ANSWER", "ASK_CLARIFICATION", "PARTIAL_ANSWER", "HANDOFF"]


@dataclass
class DecisionResult:
    """Structured consultation decision consumed by ChatService & Stage 5 Handoff."""

    decision: ConsultationDecision
    reason: str
    confidence: float
    matched_product: ProductCandidate | None = None
    verified_facts: list[str] = field(default_factory=list)
    missing_information: list[str] = field(default_factory=list)
    clarification_question: str | None = None
    handoff_reason: str | None = None
    source_refs: list[str] = field(default_factory=list)
    controlled_fallback_reply: str = ""
    never_conclude_not_sold: bool = False


class ResponseDecisionEngine:
    """Deterministic consultation decision engine enforcing DT Food anti-fabrication rules."""

    _HANDOFF_HUMAN_MARKERS = (
        "gap nhan vien", "noi chuyen voi nhan vien", "noi chuyen voi tu van vien",
        "gap tu van vien", "cho gap nguoi", "ket noi nhan vien",
        "chuyen nhan vien", "ho tro truc tiep",
    )
    _COMPLAINT_MARKERS = (
        "khieu nai", "be vo", "vo nat", "vo nap", "hong hang", "bi hong", "hang gia", "lua dao",
        "hoan tien", "den bu", "te qua", "that vong", "sai don", "phan nan",
        "giao thieu", "thieu san pham", "sai gia", "tinh sai", "khong hai long", "chat luong kem",
    )
    _SMALL_TALK_PHRASES = {
        "hello", "helo", "hi", "hii", "hi shop", "hello shop", "alo", "alooo",
        "chao", "xin chao", "shop oi", "dt food oi", "cam on", "cam on shop",
        "cam on shop nhe", "thank", "thanks", "tam biet", "bye",
    }

    def __init__(self, catalog: KnowledgeCatalogService) -> None:
        self.catalog = catalog

    @classmethod
    def _detect_query_needs(cls, query: str) -> dict[str, bool]:
        ascii_lower = strip_vietnamese_accents(query or "").lower().strip()
        cleaned_ascii = re.sub(r"[^\w\s]", "", ascii_lower).strip()
        is_small_talk = cleaned_ascii in cls._SMALL_TALK_PHRASES
        return {
            "is_small_talk": is_small_talk,
            "wants_human": any(m in ascii_lower for m in cls._HANDOFF_HUMAN_MARKERS),
            "is_complaint": any(m in ascii_lower for m in cls._COMPLAINT_MARKERS),
            "wants_price": any(k in ascii_lower for k in ("gia", "bao nhieu", "nhieu tien", "menu")),
            "wants_wholesale": any(k in ascii_lower for k in ("gia si", "dai ly", "nha phan phoi", "chiet khau", "lay si")),
            "wants_legal_entity": any(k in ascii_lower for k in ("ten phap nhan", "phap nhan", "giay phep", "co phan", "tnhh")),
            "wants_promo": any(k in ascii_lower for k in ("khuyen mai", "uu dai", "giam gia", "tang")),
            "wants_barcode": any(k in ascii_lower for k in ("barcode", "ma vach")),
            "wants_policy": any(k in ascii_lower for k in ("doi tra", "hoan tra", "giao hang", "ship", "thanh toan", "bao hanh")),
        }

    def decide(
        self,
        *,
        team_id: str,
        query: str,
        pu_res: ProductUnderstandingResult | None,
        conv_ctx: dict[str, Any] | None = None,
        rag_docs: list[Any] | None = None,
        as_of_date: str | None = None,
    ) -> DecisionResult:
        needs = self._detect_query_needs(query)
        docs = rag_docs or []
        doc_sources = sorted(
            {
                str((d.metadata or {}).get("title") or (d.metadata or {}).get("id") or "knowledge_doc")
                for d in docs
                if getattr(d, "page_content", "").strip()
            }
        )

        # 0. Small-talk greeting / thanks / farewell (consistent with ChatService)
        if needs["is_small_talk"] and (pu_res is None or pu_res.matched_product is None):
            return DecisionResult(
                decision="ANSWER",
                reason="small_talk_greeting_or_farewell",
                confidence=0.95,
                verified_facts=[f"Thương hiệu giao tiếp: {BRAND_DISPLAY_NAME}"],
                controlled_fallback_reply=(
                    f"{BRAND_DISPLAY_NAME} xin chào quý khách ạ! Quý khách cần {BRAND_DISPLAY_NAME} hỗ trợ gì ạ?"
                ),
            )

        # 1. HANDOFF: explicit human request or complaint/dispute
        if needs["wants_human"] or needs["is_complaint"]:
            h_reason = "Khách hàng có khiếu nại/sự cố đơn hàng" if needs["is_complaint"] else "Khách hàng yêu cầu gặp nhân viên hỗ trợ"
            return DecisionResult(
                decision="HANDOFF",
                reason=h_reason,
                confidence=0.98,
                matched_product=pu_res.matched_product if pu_res else None,
                handoff_reason=h_reason,
                source_refs=doc_sources,
                controlled_fallback_reply=(
                    f"Dạ {BRAND_DISPLAY_NAME} rất xin lỗi vì sự bất tiện này ạ. "
                    f"{BRAND_DISPLAY_NAME} đã ghi nhận yêu cầu và đang chuyển thông tin để nhân viên hỗ trợ kiểm tra trực tiếp cho quý khách nhé ạ."
                    if needs["is_complaint"]
                    else f"Dạ {BRAND_DISPLAY_NAME} đã ghi nhận yêu cầu và đang chuyển thông tin để nhân viên hỗ trợ liên hệ tư vấn trực tiếp cho quý khách ạ."
                ),
            )

        # 2. ASK_CLARIFICATION: ambiguous product or missing referential context
        if pu_res is not None and pu_res.status in {"ambiguous", "missing_context"}:
            q = pu_res.clarification_question or (
                f"Dạ quý khách cho {BRAND_DISPLAY_NAME} xin thêm tên sản phẩm hoặc quy cách cụ thể để em kiểm tra chính xác nhé ạ!"
            )
            return DecisionResult(
                decision="ASK_CLARIFICATION",
                reason=f"product_understanding:{pu_res.status}",
                confidence=pu_res.confidence,
                matched_product=None,
                missing_information=list(pu_res.unclear_attributes),
                clarification_question=q,
                source_refs=pu_res.sources or doc_sources,
                controlled_fallback_reply=q,
            )

        # 3. Product not found in verified catalog
        if pu_res is not None and pu_res.status == "not_found_in_verified_catalog":
            # Check unresolved company-level conflict (e.g. legal_entity_name)
            if needs["wants_legal_entity"]:
                company_conflicts = [
                    c for c in self.catalog.list_conflicts(team_id, status="pending_verification")
                    if c.get("entity_type") == "company"
                ]
                if company_conflicts:
                    return DecisionResult(
                        decision="HANDOFF",
                        reason="pending_verification_company_conflict",
                        confidence=0.9,
                        handoff_reason="Thông tin pháp nhân doanh nghiệp đang chờ xác minh giữa nhiều tài liệu",
                        controlled_fallback_reply=(
                            f"Dạ thông tin pháp nhân doanh nghiệp của {BRAND_DISPLAY_NAME} hiện có nhiều nguồn tài liệu đang chờ nhân viên xác minh. "
                            f"{BRAND_DISPLAY_NAME} xin phép chuyển nhân viên hỗ trợ kiểm tra và xác nhận chính xác giúp quý khách nhé ạ."
                        ),
                    )

            # Check if it's actually a policy/general question answered by RAG (not a product query)
            if needs["wants_policy"] and docs and not pu_res.entities.product_kind_hint:
                return DecisionResult(
                    decision="ANSWER",
                    reason="policy_grounded_in_rag",
                    confidence=0.85,
                    verified_facts=[str(d.page_content)[:250] for d in docs[:2]],
                    source_refs=doc_sources,
                )

            missing = list(pu_res.unclear_attributes or ["verified_catalog_entry"])
            return DecisionResult(
                decision="PARTIAL_ANSWER",
                reason="not_found_in_verified_catalog",
                confidence=0.2,
                missing_information=missing,
                source_refs=doc_sources,
                never_conclude_not_sold=True,
                controlled_fallback_reply=(
                    f"Dạ, hiện {BRAND_DISPLAY_NAME} chưa có đủ thông tin xác nhận về sản phẩm/quy cách này trong tài liệu. "
                    f"Quý khách có thể cho {BRAND_DISPLAY_NAME} xin thêm thời gian để nhân viên kiểm tra thông tin chính xác được không ạ?"
                ),
            )

        # 4. Matched product in verified catalog
        if pu_res is not None and pu_res.status == "matched" and pu_res.matched_product is not None:
            mp = pu_res.matched_product
            detail = self.catalog.get_product_detail(team_id, mp.product_id, as_of_date=as_of_date)
            facts: list[str] = [
                f"Sản phẩm: {mp.name} (SKU: {mp.sku or 'Chưa có'}, Loại: {mp.product_kind}, Quy cách: {mp.spec_unit or 'Chưa rõ'})"
            ]
            if mp.description:
                facts.append(f"Mô tả/Thành phần: {mp.description[:280]}")

            sources = sorted({*([mp.source_ref] if mp.source_ref else []), *doc_sources})
            missing: list[str] = []

            prices = (detail or {}).get("prices", [])
            if needs["wants_wholesale"]:
                wholesale_prices = [p for p in prices if str(p.get("price_type", "")).lower() in {"wholesale", "si", "agent", "dai_ly"}]
                if wholesale_prices:
                    for p in wholesale_prices:
                        facts.append(f"Giá {p['price_type']} ({p['spec_unit']}): {p['amount_vnd']:,}đ")
                else:
                    missing.append("giá sỉ / chính sách đại lý xác minh")
            elif prices:
                for p in prices:
                    facts.append(f"Giá {p['price_type']} ({p['spec_unit']}): {p['amount_vnd']:,}đ")
            elif needs["wants_price"]:
                missing.append("giá bán xác minh")

            active_promos = (detail or {}).get("active_promotions", [])
            if active_promos:
                for pr in active_promos:
                    facts.append(
                        f"Khuyến mãi còn hiệu lực: {pr['title']} — {pr['conditions']} ({pr['valid_from']} đến {pr['valid_to']})"
                    )
            elif needs["wants_promo"]:
                missing.append("chương trình khuyến mãi còn hiệu lực")

            # Check unresolved conflicts affecting specifically requested fields
            if pu_res.pending_conflicts:
                relevant_conflicts = []
                for c in pu_res.pending_conflicts:
                    ctype = str(c.get("entity_type", "")).lower()
                    if needs["wants_promo"] and ctype == "promotion":
                        relevant_conflicts.append(c)
                    elif needs["wants_barcode"] and ctype in {"product", "barcode"}:
                        relevant_conflicts.append(c)
                if relevant_conflicts:
                    conflict_refs = " | ".join(c["conflict_reason"] for c in relevant_conflicts)
                    missing.append(f"thông tin đang chờ xác minh ({conflict_refs})")
                    return DecisionResult(
                        decision="PARTIAL_ANSWER",
                        reason="pending_verification_conflict_on_requested_field",
                        confidence=0.6,
                        matched_product=mp,
                        verified_facts=facts,
                        missing_information=missing,
                        source_refs=sources,
                        controlled_fallback_reply=(
                            f"Dạ hiện {BRAND_DISPLAY_NAME} ghi nhận thông tin về {mp.name}, "
                            "tuy nhiên phần thông tin khuyến mãi/mã sản phẩm quý khách đang hỏi hiện đang chờ nhân viên xác minh thêm để tránh sai sót ạ."
                        ),
                    )

            if mp.verification_status == "pending_verification" and not missing:
                missing.append("trạng thái xác minh đầy đủ của sản phẩm")

            if missing:
                return DecisionResult(
                    decision="PARTIAL_ANSWER",
                    reason="partial_verified_facts_missing_" + "_".join(missing),
                    confidence=0.7,
                    matched_product=mp,
                    verified_facts=facts,
                    missing_information=missing,
                    source_refs=sources,
                    controlled_fallback_reply=(
                        f"Dạ sản phẩm {mp.name} có thông tin cơ bản trong danh mục của {BRAND_DISPLAY_NAME}, "
                        f"tuy nhiên hiện chưa có dữ liệu xác minh về {', '.join(missing)}. "
                        "Quý khách chờ nhân viên kiểm tra và báo chính xác giúp quý khách nhé ạ."
                    ),
                )

            return DecisionResult(
                decision="ANSWER",
                reason="verified_product_and_facts_available",
                confidence=max(0.8, pu_res.confidence),
                matched_product=mp,
                verified_facts=facts,
                source_refs=sources,
            )

        # 5. General / Policy / FAQ query without a specific product
        if docs:
            return DecisionResult(
                decision="ANSWER",
                reason="grounded_in_rag_docs",
                confidence=0.8,
                verified_facts=[str(d.page_content)[:250] for d in docs[:2]],
                source_refs=doc_sources,
            )

        return DecisionResult(
            decision="PARTIAL_ANSWER",
            reason="no_verified_rag_or_catalog_data",
            confidence=0.2,
            missing_information=["dữ liệu xác minh từ kho tri thức"],
            never_conclude_not_sold=True,
            controlled_fallback_reply=(
                f"Dạ hiện {BRAND_DISPLAY_NAME} chưa có đủ thông tin xác nhận về nội dung này trong tài liệu. "
                f"Quý khách cho {BRAND_DISPLAY_NAME} xin phép chuyển nhân viên hỗ trợ kiểm tra và phản hồi chính xác giúp quý khách nhé ạ."
            ),
        )

    @staticmethod
    def validate_llm_reply(reply: str, decision: DecisionResult) -> tuple[bool, str]:
        """Guardrail blocking fabricated prices, fake human acceptance, or 'not sold' hallucinations."""
        text = (reply or "").strip()
        if not text:
            return False, decision.controlled_fallback_reply or text

        ascii_lower = strip_vietnamese_accents(text).lower()

        # Never allow false claim that human agent already accepted
        if any(p in ascii_lower for p in ("nhan vien da tiep nhan", "da xac nhan tiep nhan")):
            return False, decision.controlled_fallback_reply or text

        # If missing price or partial/clarification without price in verified_facts -> block hallucinated VND amounts
        if decision.missing_information or decision.decision in {"ASK_CLARIFICATION", "HANDOFF"}:
            facts_joined = " ".join(decision.verified_facts)
            verified_nums = set(re.findall(r"\d[\d.,]{2,}", facts_joined))
            reply_prices = re.findall(r"(\d[\d.,]{2,})\s*(?:đ|d|vnd|k)\b", ascii_lower)
            for rp in reply_prices:
                if rp not in verified_nums:
                    return False, decision.controlled_fallback_reply or text

        # Block concluding company doesn't sell when never_conclude_not_sold is set
        if decision.never_conclude_not_sold:
            if any(p in ascii_lower for p in ("khong ban", "khong kinh doanh", "khong co san pham nay")):
                return False, decision.controlled_fallback_reply or text

        return True, text
