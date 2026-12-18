"""Stage 6.1 Targeted Remediation Unit & Regression Tests (isolated, offline)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from langchain_core.documents import Document

from app.config import Settings
from app.db import Database
from app.services.chat_service import ChatService
from app.services.consultation.context_manager import ConversationContextManager
from app.services.consultation.decision_engine import ResponseDecisionEngine
from app.services.consultation.evaluation import seed_evaluation_catalog
from app.services.consultation.evaluation.evaluation_runner import (
    GroundedEvaluationFakeLLM,
    _OfflineEvalEmbeddings,
)
from app.services.consultation.handoff_service import HandoffService
from app.services.consultation.knowledge_catalog import KnowledgeCatalogService
from app.services.consultation.product_understanding import ProductUnderstandingService
from app.services.knowledge_service import KnowledgeService
from app.services.rag_service import RAGService


def _build_remediation_env(tmp_path: Path):
    settings = Settings(
        app_env="test",
        app_api_keys="rem-api-key",
        db_path=str(tmp_path / "rem.db"),
        faiss_dir=str(tmp_path / "faiss"),
        embedding_provider="huggingface",
        llm_provider="groq",
        groq_api_key="dummy-groq",
        llm_single_pass_info_rag=False,
        semantic_cache_enabled=False,
        seed_on_startup=False,
        warmup_on_startup=False,
        messenger_sync_drain_in_test=True,
        order_sync_dispatch_in_test=True,
    )
    db = Database(settings.db_path)
    rag = RAGService(
        db=db,
        faiss_dir=settings.faiss_dir,
        embedding_model=settings.embedding_model,
        embeddings=_OfflineEvalEmbeddings(),
    )
    knowledge = KnowledgeService(
        db=db,
        rag_service=rag,
        data_dir=str(tmp_path / "data"),
        default_team_id="dtfood",
    )
    catalog = KnowledgeCatalogService(db, rag_service=rag)
    pu = ProductUnderstandingService(db, catalog)
    ctx_mgr = ConversationContextManager(db)
    de = ResponseDecisionEngine(catalog)
    handoff = HandoffService(db)
    chat = ChatService(
        db=db,
        knowledge_service=knowledge,
        rag_service=rag,
        settings=settings,
        llm=GroundedEvaluationFakeLLM(),
        knowledge_catalog=catalog,
        product_understanding=pu,
        context_manager=ctx_mgr,
        decision_engine=de,
        handoff_service=handoff,
    )
    seed_evaluation_catalog(catalog, team_id="dtfood", as_of_date=date(2026, 12, 16))
    return db, catalog, pu, ctx_mgr, de, handoff, chat


def test_remediation_error1_yen_tuoi_tho_800g_vs_raw(tmp_path: Path) -> None:
    db, _, pu, _, _, _, _ = _build_remediation_env(tmp_path)
    try:
        r_bowl = pu.understand(team_id="dtfood", query="Yến tươi thố 800g")
        assert r_bowl.status == "matched"
        assert r_bowl.matched_product is not None
        assert r_bowl.matched_product.sku == "DT-YT800"
        assert r_bowl.entities.product_kind_hint == "finished_product"

        r_amb = pu.understand(team_id="dtfood", query="Có bán yến tươi không?")
        assert r_amb.needs_clarification is True

        r_raw = pu.understand(team_id="dtfood", query="Ý là yến tươi thô ấy.")
        assert r_raw.entities.product_kind_hint == "raw_material"
        assert r_raw.matched_product is None or r_raw.matched_product.sku != "DT-YT800"

        r_tho = pu.understand(team_id="dtfood", query="Có loại thố không?")
        assert r_tho.status == "matched"
        assert r_tho.matched_product is not None and r_tho.matched_product.sku == "DT-YT800"
    finally:
        db.close()


def test_remediation_error2_rong_nho_direct_vs_description_and_topic_switch(tmp_path: Path) -> None:
    db, _, pu, ctx_mgr, _, _, chat = _build_remediation_env(tmp_path)
    try:
        r_rn = pu.understand(team_id="dtfood", query="Rong nho")
        assert r_rn.status == "matched"
        assert r_rn.matched_product is not None and r_rn.matched_product.sku == "DT-RN100"

        r_followup = pu.understand(team_id="dtfood", query="Còn rong nho thì sao?")
        assert r_followup.status == "matched"
        assert r_followup.matched_product is not None and r_followup.matched_product.sku == "DT-RN100"

        r_full = pu.understand(team_id="dtfood", query="Rong nho tách nước DT Food 100g")
        assert r_full.status == "matched"
        assert r_full.matched_product is not None and r_full.matched_product.sku == "DT-RN100"

        # Topic switch from Yến tươi thố 800g -> Rong nho
        chat.chat("dtfood", "u_sw", "c_sw", "Yến tươi thố 800g giá bao nhiêu?")
        chat.chat("dtfood", "u_sw", "c_sw", "Còn rong nho thì sao?", greeting_already_sent=True)
        ctx = ctx_mgr.get_context("dtfood", "u_sw", "c_sw")
        assert ctx is not None
        assert "rong nho" in str(ctx).lower() or "DT-RN100" in str(ctx)

        # Product whose description mentions rong nho still resolves when queried directly
        r_che = pu.understand(team_id="dtfood", query="Chè yến cao cấp chén 140ml")
        assert r_che.status == "matched" and r_che.matched_product.sku == "DT-YC140"
    finally:
        db.close()


def test_remediation_error3_small_talk_consistency(tmp_path: Path) -> None:
    db, _, pu, _, de, _, chat = _build_remediation_env(tmp_path)
    try:
        for q in ("hello", "Cảm ơn shop nhé"):
            r_pu = pu.understand(team_id="dtfood", query=q)
            dec = de.decide(team_id="dtfood", query=q, pu_res=r_pu)
            assert dec.decision == "ANSWER"

            resp = chat.chat("dtfood", "u_st", f"c_st_{q}", q)
            assert "DT Food" in resp.answer
            assert "1,200,000" not in resp.answer and "60,000" not in resp.answer
    finally:
        db.close()


def test_remediation_error4_pricing_and_promotion_validity_rules(tmp_path: Path) -> None:
    db, catalog, pu, _, de, _, _ = _build_remediation_env(tmp_path)
    try:
        # Verified price
        r_p = pu.understand(team_id="dtfood", query="DT-YC140 giá bao nhiêu?")
        d_p = de.decide(team_id="dtfood", query="DT-YC140 giá bao nhiêu?", pu_res=r_p, as_of_date="2026-12-16")
        assert d_p.decision == "ANSWER"
        assert any("120,000đ" in f for f in d_p.verified_facts)

        # Wholesale price missing -> PARTIAL_ANSWER (does not fabricate wholesale discount)
        r_ws = pu.understand(team_id="dtfood", query="Giá sỉ DT-YC140 khi lấy đại lý là bao nhiêu?")
        d_ws = de.decide(team_id="dtfood", query="Giá sỉ DT-YC140 khi lấy đại lý là bao nhiêu?", pu_res=r_ws, as_of_date="2026-12-16")
        assert d_ws.decision == "PARTIAL_ANSWER"

        # Active vs expired vs upcoming vs FAQ-without-date promotions
        assert len(catalog.get_active_promotions("dtfood", product_id=r_p.matched_product.product_id, as_of_date="2025-01-20")) == 1
        assert len(catalog.get_active_promotions("dtfood", product_id=r_p.matched_product.product_id, as_of_date="2026-12-16")) == 0

        r_rn = pu.understand(team_id="dtfood", query="Rong nho")
        assert len(catalog.get_active_promotions("dtfood", product_id=r_rn.matched_product.product_id, as_of_date="2026-12-16")) == 0
        assert len(catalog.get_active_promotions("dtfood", product_id=r_rn.matched_product.product_id, as_of_date="2027-06-15")) == 1

        # Pending_verification FAQ promo without dates (DT-YS70) must NEVER be active
        r_ys = pu.understand(team_id="dtfood", query="Sữa yến trẻ em 70ml")
        assert len(catalog.get_active_promotions("dtfood", product_id=r_ys.matched_product.product_id, as_of_date="2026-12-16")) == 0
    finally:
        db.close()


def test_remediation_error5_decisions_handoff_and_batch_idempotency(tmp_path: Path) -> None:
    db, _, pu, _, de, handoff, _ = _build_remediation_env(tmp_path)
    try:
        complaints = (
            "Cho tôi gặp nhân viên tư vấn trực tiếp",
            "Shop giao thiếu hàng trong đơn rồi",
            "Sản phẩm bị hỏng hàng",
            "Đơn của tôi bị tính sai giá",
        )
        for q in complaints:
            dec = de.decide(team_id="dtfood", query=q, pu_res=pu.understand(team_id="dtfood", query=q))
            assert dec.decision == "HANDOFF"

        # Policy with no RAG data -> PARTIAL_ANSWER (not HANDOFF, not fabricated)
        dec_no_pol = de.decide(
            team_id="dtfood",
            query="Chính sách bảo hành đặc biệt thế nào?",
            pu_res=pu.understand(team_id="dtfood", query="Chính sách bảo hành đặc biệt thế nào?"),
            rag_docs=[],
        )
        assert dec_no_pol.decision == "PARTIAL_ANSWER"

        # Policy with RAG data -> ANSWER
        dec_pol = de.decide(
            team_id="dtfood",
            query="Chính sách giao hàng như thế nào?",
            pu_res=pu.understand(team_id="dtfood", query="Chính sách giao hàng như thế nào?"),
            rag_docs=[Document(page_content="Giao hàng toàn quốc 24-48h.", metadata={"title": "Policy"})],
        )
        assert dec_pol.decision == "ANSWER"

        # Handoff batch idempotency: [mid_1, mid_2] then replay [mid_1] and [mid_2, mid_3]
        h1 = handoff.create_handoff(
            team_id="dtfood",
            user_id="u_idemp",
            conversation_id="c_idemp",
            customer_need="Hỗ trợ đơn hàng",
            related_products=[],
            confirmed_info=[],
            open_questions=[],
            reason="Khách yêu cầu gặp nhân viên",
            event_ids=["mid_1", "mid_2"],
        )
        assert h1 is not None and h1.get("id")
        h_replay = handoff.create_handoff(
            team_id="dtfood",
            user_id="u_idemp",
            conversation_id="c_idemp",
            customer_need="Hỗ trợ đơn hàng",
            related_products=[],
            confirmed_info=[],
            open_questions=[],
            reason="Khách yêu cầu gặp nhân viên",
            event_ids=["mid_1"],
        )
        assert h_replay["id"] == h1["id"]

        # Distinct new event_id mid_3 creates a separate handoff
        h2 = handoff.create_handoff(
            team_id="dtfood",
            user_id="u_idemp",
            conversation_id="c_idemp",
            customer_need="Yêu cầu mới",
            related_products=[],
            confirmed_info=[],
            open_questions=[],
            reason="Khiếu nại mới",
            event_ids=["mid_3"],
        )
        assert h2["id"] != h1["id"]

        # Team isolation
        assert handoff.get_pending_handoffs("other_team") == []
    finally:
        db.close()
