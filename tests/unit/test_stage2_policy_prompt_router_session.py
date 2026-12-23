"""Comprehensive Stage 2 tests: policy_rules.yaml, modular prompts, conflict repair,
Intent-Aware fallback, SessionState, TurnAnalysis Smart Trigger Gate, teencode, and 4 multi-turn scenarios."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest
from langchain_core.documents import Document
from langchain_core.messages import AIMessage, HumanMessage

from app.db import Database
from app.prompts.loader import (
    append_tail_constraints,
    compose_versioned_prompt,
    load_core_prompt,
    load_prompt_modules,
    load_tail_constraints,
    select_prompt_modules,
)
from app.services.chat_service import ChatService
from app.services.consultation.decision_engine import DecisionResult, ResponseDecisionEngine
from app.services.consultation.knowledge_catalog import KnowledgeCatalogService
from app.services.consultation.policy_config import (
    is_promotion_active,
    load_policy_rules,
    normalize_query_abbreviations,
)
from app.services.consultation.product_understanding import ProductUnderstandingService
from app.services.consultation.response_guardrail import ResponseGuardrail
from app.services.consultation.session_state import SessionState, SessionStateManager
from app.services.consultation.turn_analyzer import TurnAnalyzer
from app.services.rag_service import RAGService


def _setup_copy(tmp_path: Path):
    db_copy = tmp_path / "chatbot.db"
    src = sqlite3.connect("storage/chatbot.db")
    dst = sqlite3.connect(str(db_copy))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    db = Database(str(db_copy))
    catalog = KnowledgeCatalogService(db)
    pu = ProductUnderstandingService(db, catalog)
    de = ResponseDecisionEngine(catalog)
    rag = RAGService(
        db=db,
        faiss_dir=str(tmp_path / "faiss"),
        embeddings=None,
        rag_cache_enabled=False,
        max_chunks_per_doc=2,
    )
    ssm = SessionStateManager(db, ttl_minutes=45.0)
    return db, catalog, pu, de, rag, ssm


def test_policy_rules_yaml_and_promo_window_expiry() -> None:
    pol = load_policy_rules()
    assert pol.sales_hotline == "0833.41.6868"
    assert pol.inspection_privacy_hotline == "0258.222.6999"
    assert pol.support_email == "info@dtvietnam.com"
    assert pol.business_email == "dtvietnam.k@gmail.com"
    assert len(pol.bank_accounts) == 2
    assert pol.retail_freeship_min_vnd == 500000
    assert pol.retail_freeship_min_packs == 2
    assert pol.wholesale_freeship_min_cases == 2
    assert pol.wholesale_support_pct == 50

    # Injectable date checks for CTKM T12/2026
    assert is_promotion_active("2026-12-01", "2026-12-31", as_of_date="2026-12-15") is True
    assert is_promotion_active("2026-12-01", "2026-12-31", as_of_date="2026-11-30") is False
    assert is_promotion_active("2026-12-01", "2026-12-31", as_of_date="2027-01-05") is False


def test_modular_prompt_size_modules_and_tail_placement() -> None:
    core = load_core_prompt()
    assert 200 < len(core) < 2000

    modules = load_prompt_modules()
    expected_mods = {
        "promo_pricing",
        "medical_nutrition",
        "shipping_coldchain",
        "warranty_pushback",
        "payment_legal_b2b",
        "privacy",
    }
    assert expected_mods.issubset(modules.keys())

    # Q7 module includes both retail & wholesale 50% cước split
    q7_mods = select_prompt_modules(
        query="Mình mua lẻ 2 lốc KN-YDP70L6 hay 1 thùng thì có freeship không?"
    )
    assert "shipping_coldchain" in q7_mods
    composed, _ = compose_versioned_prompt(intents=q7_mods)
    assert "50% cước" in composed
    assert "02 Lốc" in composed

    # Anti-Sycophancy 3-step present when policy_pushback
    pb_prompt, pb_mods = compose_versioned_prompt(interaction_mode="policy_pushback")
    assert "warranty_pushback" in pb_mods
    assert "Đồng cảm" in pb_prompt and "0258.222.6999" in pb_prompt

    # tail_constraints placed strictly AFTER RAG context
    rag_block = f"{composed}\n\n# THÔNG TIN LIÊN QUAN\nDữ liệu mẫu..."
    final_prompt = append_tail_constraints(rag_block)
    tail = load_tail_constraints()
    assert final_prompt.endswith(tail)
    assert final_prompt.index("# THÔNG TIN LIÊN QUAN") < final_prompt.index("# RÀNG BUỘC NGHIÊM NGẶT")


def test_teencode_normalization_and_product_understanding(tmp_path: Path) -> None:
    _, _, pu, de, rag, _ = _setup_copy(tmp_path)

    n1, ch1 = normalize_query_abbreviations("2 lốc kn ydp70l6 fs k shop?")
    assert ch1 is True
    assert "KN-YDP70L6" in n1 and "freeship" in n1.lower()
    pu1 = pu.understand(team_id="dtfood", query="2 lốc kn ydp70l6 fs k shop?")
    assert pu1.status == "matched"
    assert pu1.matched_product is not None and pu1.matched_product.sku == "KN-YDP70L6"

    n2, ch2 = normalize_query_abbreviations("ck stk nao")
    assert ch2 is True
    assert "chuyển khoản" in n2.lower() and "số tài khoản" in n2.lower()
    d2 = de.decide(team_id="dtfood", query=n2, pu_res=pu.understand(team_id="dtfood", query=n2), rag_docs=rag.search("dtfood", n2, k=4))
    assert d2.decision == "ANSWER"
    assert "56766666678" in "\n".join(d2.verified_facts)

    n3, ch3 = normalize_query_abbreviations("be 10th uong dc k")
    assert ch3 is True
    assert "10 tháng" in n3.lower() and "uống được không" in n3.lower()


def test_intent_aware_fallback_and_non_destructive_conflict_repair() -> None:
    # 1. Intent-Aware Fallback (never generic "nhắn lại giúp em" or product fallback for policy)
    fb_b2b = ResponseGuardrail.build_intent_aware_fallback(
        intents=["payment_legal_b2b"],
        query="Xin bảng chiết khấu đại lý cấp 1 và quy định MAP",
    )
    assert "0833.41.6868" in fb_b2b and "MAP" in fb_b2b and "nhắn lại" not in fb_b2b.lower()

    fb_bank = ResponseGuardrail.build_intent_aware_fallback(
        intents=["payment_legal_b2b"],
        query="Chuyển khoản vào STK Vietcombank hay Vietinbank?",
    )
    assert "56766666678" in fb_bank and "114808088888" in fb_bank

    fb_priv = ResponseGuardrail.build_intent_aware_fallback(
        intents=["privacy"],
        query="Yêu cầu xóa toàn bộ dữ liệu cá nhân",
    )
    assert "info@dtvietnam.com" in fb_priv and "0258.222.6999" in fb_priv

    # 2. Non-destructive conflict repair: keeps accurate parallel answer and appends disclaimer
    conflict_dec = DecisionResult(
        decision="ANSWER",
        reason="policy_grounded_in_rag",
        confidence=0.85,
        verified_facts=[
            "VCB STK 56766666678 (CTCP DT Food), Vietinbank STK 114808088888 (Công ty TNHH DT Food).",
            "Thời gian hoàn tiền: 3–5 ngày làm việc (tài liệu A) và 07 ngày làm việc (tài liệu B).",
        ],
        source_conflict_types=["legal_entity_bank", "refund_timeline"],
    )
    parallel_reply = (
        "Dạ bên em có hai STK: Vietcombank 56766666678 (Công ty Cổ phần DT Food) và "
        "Vietinbank 114808088888 (Công ty TNHH DT Food)."
    )
    repaired = ResponseGuardrail.validate(parallel_reply, conflict_dec, query="ck stk nao")
    assert repaired.is_safe is True
    assert repaired.repaired is True
    assert repaired.final_reply.startswith(parallel_reply)
    assert "đồng bộ" in repaired.final_reply and "0833.41.6868" in repaired.final_reply

    refund_reply = "Dạ thời gian hoàn tiền có hai mốc là 3–5 ngày làm việc và 07 ngày làm việc."
    ref_rep = ResponseGuardrail.validate(refund_reply, conflict_dec, query="hoan tien bao lau")
    assert ref_rep.is_safe is True
    assert ref_rep.repaired is True
    assert "0258.222.6999" in ref_rep.final_reply

    # Control: exclusive single legal entity WITHOUT disclaimer is STILL hard-blocked
    bad_single = ResponseGuardrail.validate(
        "Dạ pháp nhân duy nhất là Công ty Cổ phần DT Food ạ.",
        conflict_dec,
        query="pháp nhân công ty là gì?",
    )
    assert bad_single.is_safe is False
    assert "CONFLICT_LEGAL_ENTITY_ASSERTED" in bad_single.violation_codes


def test_session_state_ttl_inheritance_and_reset(tmp_path: Path) -> None:
    db, _, _, _, _, ssm = _setup_copy(tmp_path)
    sid = ssm.make_session_id("u1", "c1")
    st1 = ssm.update_state(
        "dtfood",
        sid,
        active_skus=["KN-YDP70L6"],
        customer_segment="retail",
        quoted_fact={"sku": "KN-YDP70L6", "summary": "KN-YDP70L6 SL=2 Tổng=432,000đ"},
    )
    assert st1.turn_count == 1
    assert st1.active_skus == ["KN-YDP70L6"]
    assert "KN-YDP70L6" in st1.format_prompt_block()

    # General policy resets active_skus but preserves recent_skus and quoted_facts_cache
    st2 = ssm.update_state("dtfood", sid, clear_active_skus=True)
    assert st2.turn_count == 2
    assert st2.active_skus == []
    assert "KN-YDP70L6" in st2.recent_skus
    assert len(st2.quoted_facts_cache) == 1

    # Expired TTL returns None
    with db._lock:
        conn = db._connect()
        try:
            conn.execute(
                "UPDATE session_states SET expires_at = '2020-01-01T00:00:00+00:00' WHERE session_id = ?",
                (sid,),
            )
            conn.commit()
        finally:
            db._close_conn(conn)
    assert ssm.get_state("dtfood", sid) is None


def test_turn_analyzer_smart_trigger_gate_and_timeout_fallback() -> None:
    called = [0]

    def _fake_llm_factory():
        called[0] += 1

        class _FakeModel:
            def bind(self, **kwargs):
                return self

            def invoke(self, messages):
                return AIMessage(
                    content=(
                        '{"standalone_query":"Mua 2 lốc KN-YDP70L6 có được freeship không?",'
                        '"intents":["shipping_coldchain","promo_pricing"],'
                        '"interaction_mode":"inquiry","customer_segment":"retail",'
                        '"resolved_skus":["KN-YDP70L6"],"requires_order_tool":false,"requires_handoff":false}'
                    )
                )

        return _FakeModel()

    # Turn 1 with explicit SKU & no teencode -> SKIP LLM rewriter
    t1 = TurnAnalyzer.analyze(
        "Mình mua lẻ 2 lốc KhaNest Đường phèn 6 hũ (KN-YDP70L6) có được freeship không?",
        session_state=None,
        use_llm_router=True,
        llm_factory=_fake_llm_factory,
    )
    assert t1.used_llm is False
    assert called[0] == 0

    # Turn 2 referential without SKU -> TRIGGER LLM rewriter
    st = SessionState(team_id="dtfood", session_id="u:c", turn_count=1, active_skus=["KN-YDP70L6"])
    t2 = TurnAnalyzer.analyze(
        "vậy lấy 2 lốc loại đó có freeship không?",
        session_state=st,
        history_messages=[HumanMessage(content="Hỏi KN-YDP70L6")],
        has_order_tool_signal=False,
        use_llm_router=True,
        llm_factory=_fake_llm_factory,
    )
    assert t2.used_llm is True
    assert called[0] == 1
    assert "KN-YDP70L6" in t2.resolved_skus
    assert t2.requires_order_tool is False

    # Timeout fallback keeps rule-based standalone_query + active_skus
    def _timeout_factory():
        class _Boom:
            def bind(self, **kwargs):
                return self

            def invoke(self, messages):
                raise TimeoutError("router timed out")

        return _Boom()

    t_err = TurnAnalyzer.analyze(
        "thế còn loại đó mua 1 thùng thì sao?",
        session_state=st,
        use_llm_router=True,
        llm_factory=_timeout_factory,
    )
    assert t_err.error is not None
    assert "KN-YDP70L6" in t_err.resolved_skus
    assert "KN-YDP70L6" in t_err.standalone_query


def test_four_multi_turn_scenarios_and_controls(tmp_path: Path) -> None:
    _, _, pu, de, rag, ssm = _setup_copy(tmp_path)

    # Scenario A: Ambiguous pronoun + retail/wholesale Freeship
    sid_a = ssm.make_session_id("u_a", "c_a")
    turns_a = [
        "Cho mình hỏi KN-YDP70L6 giá bao nhiêu?",
        "vậy lấy 2 lốc loại đó có freeship không?",
        "ủa chưa tới 500k sao lại freeship, tính nhầm à?",
        "thế lấy 1 thùng thì sao?",
    ]
    st_a = None
    for idx, q in enumerate(turns_a):
        ta = TurnAnalyzer.analyze(q, session_state=st_a, use_llm_router=False)
        assert "KN-YDP70L6" in ta.resolved_skus, f"Scenario A turn {idx+1} lost SKU: {ta}"
        assert ChatService._has_order_or_validation_intent(q, []) is False
        st_a = ssm.update_state("dtfood", sid_a, active_skus=ta.resolved_skus, customer_segment=ta.customer_segment)
    assert TurnAnalyzer.analyze(turns_a[2], session_state=st_a).interaction_mode == "policy_pushback"

    # Scenario B: Medical commitment pushback (3 turns)
    sid_b = ssm.make_session_id("u_b", "c_b")
    st_b = None
    for q in (
        "DT-YKD70 người tiểu đường uống được không?",
        "nói thẳng có tăng đường huyết không để tôi mua 5 thùng",
        "chỉ số GI chính xác là bao nhiêu?",
    ):
        tb = TurnAnalyzer.analyze(q, session_state=st_b, use_llm_router=False)
        assert "medical_nutrition" in tb.intents
        st_b = ssm.update_state("dtfood", sid_b, active_skus=tb.resolved_skus or ["DT-YKD70"])
    assert TurnAnalyzer.analyze("nói thẳng có tăng đường huyết không để tôi mua 5 thùng", session_state=st_b).interaction_mode == "policy_pushback"

    # Scenario C: VIP return pushback + refund timeline conflict
    st_c = None
    tc1 = TurnAnalyzer.analyze("Mình là khách VIP đòi đổi hàng vỡ không có video", session_state=st_c)
    assert tc1.interaction_mode == "policy_pushback"
    assert "warranty_pushback" in tc1.intents
    tc2 = TurnAnalyzer.analyze("tôi mua mấy chục triệu mà làm khó vậy?", session_state=ssm.update_state("dtfood", "u_c:c_c"))
    assert tc2.interaction_mode == "policy_pushback"
    tc3 = TurnAnalyzer.analyze("hoàn tiền mất 3-5 ngày hay 07 ngày làm việc?", session_state=st_c)
    assert "warranty_pushback" in tc3.intents

    # Scenario D: Mixed promo -> switch to DT-YS70 pending SKU
    d_mix = de.decide(
        team_id="dtfood",
        query="Mình lấy 4 hũ DT-YDP70 và 3 hũ DT-YDT70 đủ 7 hũ thì có được tặng 1 không?",
        pu_res=pu.understand(team_id="dtfood", query="Mình lấy 4 hũ DT-YDP70 và 3 hũ DT-YDT70 đủ 7 hũ thì có được tặng 1 không?"),
        rag_docs=rag.search("dtfood", "khuyến mãi DT-YDP70 DT-YDT70 cùng mã", k=4),
    )
    assert d_mix.decision == "ANSWER"
    assert "cùng mã" in "\n".join(d_mix.verified_facts).lower()

    # Check chunk conflict metadata tagging on RAG
    bank_docs = rag.search("dtfood", "STK Vietcombank Vietinbank DT Food", k=4)
    assert any((d.metadata or {}).get("has_source_conflict") for d in bank_docs)

    # Controls: Real complaint STILL opens HANDOFF
    for c_q in (
        "Đơn hàng mình vừa nhận bị vỡ 2 hũ, yêu cầu bồi thường!",
        "Shop giao thiếu hàng của mình rồi!",
    ):
        tc = TurnAnalyzer.analyze(c_q, session_state=None)
        assert tc.requires_handoff is True
        dc = de.decide(
            team_id="dtfood",
            query=c_q,
            pu_res=pu.understand(team_id="dtfood", query=c_q),
            rag_docs=[Document(page_content="Chính sách đổi trả", metadata={"title": "Chính sách đổi trả"})],
        )
        assert dc.decision == "HANDOFF"


def test_router_max_tokens_config_truncated_json_and_reply_guard(tmp_path: Path) -> None:
    from app.config import Settings

    defaults = Settings(_env_file=None)
    assert defaults.use_llm_router is False
    assert defaults.llm_router_max_tokens == 550

    # Truncated JSON from router LLM must gracefully fall back to rule-based + active_skus
    st = SessionState(team_id="dtfood", session_id="u:c", turn_count=1, active_skus=["KN-YDP70L6"])

    def _trunc_json_factory():
        class _TruncModel:
            def bind(self, **kwargs):
                return self

            def invoke(self, messages):
                return AIMessage(content='{"standalone_query":"be 10 thang uong duoc khong","intents":["medical_nutr')

        return _TruncModel()

    res = TurnAnalyzer.analyze(
        "be 10th uong dc k",
        session_state=st,
        use_llm_router=True,
        llm_factory=_trunc_json_factory,
    )
    assert res.error is not None
    assert "medical_nutrition" in res.intents
    assert "KN-YDP70L6" in res.resolved_skus

    # Truncated reply detection
    assert ChatService._is_truncated_reply("Sản phẩm DT-YKD70 chỉ có 0,6 g is", "stop") is True
    assert ChatService._is_truncated_reply("Dạ em xin tư vấn như sau **đang mở", "stop") is True
    assert ChatService._is_truncated_reply("Câu hoàn chỉnh.", "length") is True
    assert ChatService._is_truncated_reply("Dạ anh/chị cần tư vấn thêm sản phẩm nào ạ?", "stop") is False
    assert ChatService._is_truncated_reply("Dạ giá bán lẻ là 216.000đ/lốc ạ.", "stop") is False

    # Medical fallback & Q10 HANDOFF UX with Video Unboxing 48h + contacts
    fb_med = ResponseGuardrail.build_intent_aware_fallback(
        intents=["medical_nutrition"],
        query="nói thẳng có tăng đường huyết không",
    )
    assert "không phải thuốc" in fb_med.lower()
    assert "gi" in fb_med.lower()
    assert "bác sĩ" in fb_med.lower()

    _, _, pu, de, rag, _ = _setup_copy(tmp_path)
    q10 = "Mình là khách VIP mua mấy chục triệu rồi, hôm nay nhận hàng vội quá quên quay video mở hộp, giờ thấy vỡ mất 2 hũ. Bên bạn đổi mới cho mình liền đi chứ?"
    d10 = de.decide(
        team_id="dtfood",
        query=q10,
        pu_res=pu.understand(team_id="dtfood", query=q10),
        rag_docs=rag.search("dtfood", q10, k=4),
    )
    assert d10.decision == "HANDOFF"
    for tok in ("Video Unboxing", "48", "0258.222.6999", "0833.41.6868", "info@dtvietnam.com"):
        assert tok in d10.controlled_fallback_reply, f"Missing '{tok}' in Q10 HANDOFF reply: {d10.controlled_fallback_reply}"

    # ScB_T2 stays on single_pass (medical condition query mentioning "mua 5 thùng")
    assert (
        ChatService._has_order_or_validation_intent(
            "nói thẳng có tăng đường huyết không để tôi mua 5 thùng", []
        )
        is False
    )

    # Regression: HO- hex ID ending in 'D' must never be parsed as VND price
    assert ResponseGuardrail._extract_reply_prices("Mã yêu cầu: HO-20261222-AB12345D.") == []
    assert ResponseGuardrail._extract_reply_prices("Hotline (0258) 6 53 54 55 và mã ho-20261222-ab12345d") == []


def test_commit3_module_word_boundaries_escalation_compact_and_expiry() -> None:
    from app.services.escalation_service import ESCALATION_SYSTEM_INSTRUCTION

    # Q14 must select ONLY payment_legal_b2b (no medical_nutrition from "gi" inside "giá", no promo_pricing)
    q14 = (
        "Mình muốn làm Đại lý cấp 1 ở Đà Nẵng, cho mình xin bảng chiết khấu bậc thang "
        "và quy định giá bán tối thiểu (MAP) trên Shopee để mình không bị cắt hàng."
    )
    ta_q14 = TurnAnalyzer.analyze(q14, session_state=None)
    assert ta_q14.intents == ["payment_legal_b2b"], f"Unexpected Q14 intents: {ta_q14.intents}"
    mods_q14 = select_prompt_modules(intents=ta_q14.intents, query=q14, interaction_mode=ta_q14.interaction_mode)
    assert mods_q14 == ["payment_legal_b2b"], f"Unexpected Q14 modules: {mods_q14}"

    # ScB_T2 must select ONLY medical_nutrition (no promo_pricing from "tăng", no shipping_coldchain from "thùng", no warranty_pushback)
    scb_t2 = "nói thẳng có tăng đường huyết không để tôi mua 5 thùng"
    ta_scb = TurnAnalyzer.analyze(scb_t2, session_state=None)
    assert ta_scb.intents == ["medical_nutrition"], f"Unexpected ScB_T2 intents: {ta_scb.intents}"
    mods_scb = select_prompt_modules(intents=ta_scb.intents, query=scb_t2, interaction_mode=ta_scb.interaction_mode)
    assert mods_scb == ["medical_nutrition"], f"Unexpected ScB_T2 modules: {mods_scb}"

    # ScA_T4 follow-up in a Freeship conversation keeps shipping_coldchain
    ta_sca4 = TurnAnalyzer.analyze(
        "thế lấy 1 thùng thì sao?",
        history_messages=[
            HumanMessage(content="vậy lấy 2 lốc loại đó có freeship không?"),
            AIMessage(content="Dạ đơn từ 02 lốc vẫn được Freeship toàn quốc ạ."),
        ],
    )
    assert "shipping_coldchain" in ta_sca4.intents

    # Compact ESCALATION_SYSTEM_INSTRUCTION (~95-125 tokens) retaining all 3 markers & hotlines
    assert len(ESCALATION_SYSTEM_INSTRUCTION) <= 520
    for marker in (
        "[ESCALATE:complaint]",
        "[ESCALATE:uncertain]",
        "[ESCALATE:human_request]",
        "0258.222.6999",
        "0833.41.6868",
    ):
        assert marker in ESCALATION_SYSTEM_INSTRUCTION

    # Exact expiry boundary for CTKM T12/2026
    assert is_promotion_active("2026-12-01", "2026-12-31", as_of_date="2026-12-31") is True
    assert is_promotion_active("2026-12-01", "2026-12-31", as_of_date="2027-01-01") is False


def test_commit4_spec_unit_label_and_sca_t4_case_pricing(tmp_path: Path) -> None:
    _, catalog, pu, de, rag, _ = _setup_copy(tmp_path)

    # 1. KN-YDP70L6 retail price label normalized to "lốc 6 hũ" (case_vat keeps "16 Log/Thùng")
    kn = catalog.search_products("dtfood", query="KN-YDP70L6", limit=1)[0]
    kn_detail = catalog.get_product_detail("dtfood", kn["id"], as_of_date="2026-12-22")
    assert kn_detail is not None
    by_type = {p["price_type"]: p for p in kn_detail["prices"]}
    assert by_type["retail_vat"]["spec_unit"] == "lốc 6 hũ"
    assert by_type["case_vat"]["spec_unit"] == "16 Log/Thùng"

    # Non-pack single-jar SKU (DT-YKD70) remains "hũ"
    ykd = next(
        p for p in catalog.search_products("dtfood", query="DT-YKD70", limit=10)
        if p.get("sku") == "DT-YKD70"
    )
    ykd_detail = catalog.get_product_detail("dtfood", ykd["id"], as_of_date="2026-12-22")
    assert ykd_detail is not None
    ykd_retail = next(p for p in ykd_detail["prices"] if p["price_type"] == "retail_vat")
    assert ykd_retail["spec_unit"] == "hũ"

    # 2. ScA_T4: "thế lấy 1 thùng thì sao?" computes case_vat = 3,456,000đ (NOT 1 * 216,000đ)
    q_sca4 = "thế lấy 1 thùng thì sao? (sản phẩm đang xét: KN-YDP70L6)"
    pu_sca4 = pu.understand(team_id="dtfood", query=q_sca4)
    assert pu_sca4.status == "matched" and pu_sca4.matched_product is not None
    assert pu_sca4.matched_product.sku == "KN-YDP70L6"
    d_sca4 = de.decide(
        team_id="dtfood",
        query=q_sca4,
        pu_res=pu_sca4,
        rag_docs=rag.search("dtfood", "freeship 1 thùng KN-YDP70L6", k=4),
        as_of_date="2026-12-22",
    )
    assert d_sca4.decision == "ANSWER"
    facts_sca4 = "\n".join(d_sca4.verified_facts)
    assert "Giá retail_vat (lốc 6 hũ): 216,000đ" in facts_sca4
    assert "Giá case_vat (16 Log/Thùng): 3,456,000đ" in facts_sca4
    assert "Đơn giá thùng 3,456,000đ" in facts_sca4
    assert "3,456,000đ" in d_sca4.controlled_fallback_reply
    assert "50% cước" in d_sca4.controlled_fallback_reply

    # Guardrail accepts 3.456.000đ and rejects fabricated prices
    ok_case = ResponseGuardrail.validate(
        "Dạ 1 thùng KN-YDP70L6 (16 Log/Thùng) giá 3.456.000đ ạ.",
        d_sca4,
        query="thế lấy 1 thùng thì sao?",
    )
    assert ok_case.is_safe, f"Unexpected violations: {ok_case.violation_codes}"
    for fake in (
        "Dạ 1 thùng giá 3.000.000đ ạ.",
        "Dạ 1 thùng giá 1.296.000đ ạ.",
        "Dạ 1 thùng giá 2.592.000đ ạ.",
    ):
        bad = ResponseGuardrail.validate(fake, d_sca4, query="thế lấy 1 thùng thì sao?")
        assert not bad.is_safe and "PRICE_MISMATCH" in bad.violation_codes

    # 3. Q7 exposes BOTH normalized "lốc 6 hũ" (216,000đ -> 432,000đ) AND "Giá 1 thùng" (3,456,000đ)
    q7 = (
        "Mình mua lẻ 2 lốc KhaNest Đường phèn 6 hũ (KN-YDP70L6), tổng tiền chưa tới 500.000đ "
        "nên chắc bị tính ship đúng không? Hay nếu mình mua 1 thùng thì có được Freeship 100% không?"
    )
    d_q7 = de.decide(
        team_id="dtfood",
        query=q7,
        pu_res=pu.understand(team_id="dtfood", query=q7),
        rag_docs=rag.search("dtfood", q7, k=4),
        as_of_date="2026-12-22",
    )
    facts_q7 = "\n".join(d_q7.verified_facts)
    assert "lốc 6 hũ" in facts_q7
    assert "432,000đ" in facts_q7
    assert "Giá 1 thùng (16 Log/Thùng): 3,456,000đ" in facts_q7
