"""Stage 6.5.1 Regression Tests: Direct RAG Grounded Prompt & Brand Small-Talk."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.config import Settings
from app.db import Database
from app.services.chat_service import ChatService
from app.services.consultation.context_manager import ConversationContextManager
from app.services.consultation.decision_engine import ResponseDecisionEngine
from app.services.consultation.evaluation import seed_evaluation_catalog
from app.services.consultation.evaluation.evaluation_runner import _OfflineEvalEmbeddings
from app.services.consultation.handoff_service import HandoffService
from app.services.consultation.knowledge_catalog import KnowledgeCatalogService
from app.services.consultation.product_understanding import ProductUnderstandingService
from app.services.knowledge_service import KnowledgeService
from app.services.llm_router import LLMCandidate, LLMRouter
from app.services.providers.llm import LLMCapabilities
from app.services.rag_service import RAGService


class _PromptCapturingFakeLLM(BaseChatModel):
    """Records every SystemMessage prompt received by the LLM and returns a grounded reply."""

    captured_system_prompts: list[str] = []
    call_count: int = 0
    raise_once: Exception | None = None

    @property
    def _llm_type(self) -> str:
        return "prompt-capturing-fake-llm"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "_PromptCapturingFakeLLM":
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.call_count += 1
        if self.raise_once is not None:
            exc = self.raise_once
            self.raise_once = None
            raise exc
        sys_text = "\n".join(
            str(m.content) for m in messages if getattr(m, "type", "") == "system"
        )
        self.captured_system_prompts.append(sys_text)
        if "# LƯỢT CHÀO HỎI" in sys_text:
            reply = "Dạ DT Food xin chào anh/chị ạ! Anh/chị đang cần em tư vấn sản phẩm nào ạ?"
        elif "# LƯỢT CẢM ƠN / TẠM BIỆT" in sys_text:
            reply = "Dạ DT Food cảm ơn anh/chị nhiều ạ! Cần hỗ trợ thêm anh/chị cứ nhắn em nhé."
        elif "1,200,000đ" in sys_text:
            reply = "Dạ Yến tươi thố 800g có giá 1.200.000đ và đang áp dụng CTKM mua 3 tặng 1 ạ."
        elif "60,000đ" in sys_text:
            reply = "Dạ shop có DTNest TPBS Sữa yến trẻ em 70ml (DT-YS70) giá 60.000đ/hũ ạ."
        else:
            reply = "Dạ em đã ghi nhận thông tin và hỗ trợ anh/chị ngay ạ."
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=reply))])


def _build_env(tmp_path: Path, *, single_pass: bool = True, llm: Any = None, router: LLMRouter | None = None):
    settings = Settings(
        app_env="test",
        app_api_keys="s651-key",
        db_path=str(tmp_path / "s651.db"),
        faiss_dir=str(tmp_path / "faiss"),
        embedding_provider="huggingface",
        llm_provider="groq",
        groq_api_key="dummy-groq",
        llm_single_pass_info_rag=single_pass,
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
    seed_evaluation_catalog(catalog, team_id="dtfood", as_of_date=date(2026, 12, 16))
    pu = ProductUnderstandingService(db, catalog)
    ctx_mgr = ConversationContextManager(db)
    de = ResponseDecisionEngine(catalog)
    handoff = HandoffService(db)
    fake_llm = llm or _PromptCapturingFakeLLM()
    chat = ChatService(
        db=db,
        knowledge_service=knowledge,
        rag_service=rag,
        settings=settings,
        llm=fake_llm,
        llm_router=router,
        knowledge_catalog=catalog,
        product_understanding=pu,
        context_manager=ctx_mgr,
        decision_engine=de,
        handoff_service=handoff,
    )
    return db, chat, fake_llm


def test_direct_rag_single_pass_passes_grounded_prompt_with_empty_faiss(tmp_path: Path) -> None:
    db, chat, fake_llm = _build_env(tmp_path, single_pass=True)
    try:
        # 1. Verified product + price + promo with empty FAISS
        r_price = chat.chat("dtfood", "u1", "c1", "Yến tươi thố 800g giá bao nhiêu?")
        assert "1.200.000" in r_price.answer
        assert len(fake_llm.captured_system_prompts) == 1
        prompt_sent = fake_llm.captured_system_prompts[0]
        assert "# NGỮ CẢNH SẢN PHẨM ĐÃ XÁC ĐỊNH" in prompt_sent
        assert "# QUYẾT ĐỊNH TƯ VẤN:" in prompt_sent
        assert "1,200,000đ" in prompt_sent
        assert "Mua 3 tặng 1" in prompt_sent or "mua 3 tặng 1" in prompt_sent
        assert "LƯU Ý XÁC MINH" in prompt_sent  # conflict notice preserved
        assert prompt_sent.count("# QUYẾT ĐỊNH TƯ VẤN:") == 1  # no duplication

        # 2. Catalog lookup for DT-YS70 with empty FAISS
        r_ys = chat.chat("dtfood", "u2", "c2", "Shop có Sữa yến trẻ em 70ml không?")
        assert "60.000" in r_ys.answer or "Sữa yến trẻ em 70ml" in r_ys.answer
        assert "DT-YS70" in fake_llm.captured_system_prompts[1]
    finally:
        db.close()


def test_direct_rag_fallback_and_provider_failover_preserve_grounded_prompt(tmp_path: Path) -> None:
    primary = _PromptCapturingFakeLLM(raise_once=RuntimeError("tool_use_failed: bad json"))
    fallback = _PromptCapturingFakeLLM()
    cands = [
        LLMCandidate(
            provider_name="primary",
            model_name="m1",
            capabilities=LLMCapabilities(provider_name="primary", model_name="m1", supports_tool_calling=True),
            model_factory=lambda: primary,
        ),
        LLMCandidate(
            provider_name="secondary",
            model_name="m2",
            capabilities=LLMCapabilities(provider_name="secondary", model_name="m2", supports_tool_calling=True),
            model_factory=lambda: fallback,
        ),
    ]
    router = LLMRouter(cands, max_retries=0, circuit_breaker_enabled=True)
    db, chat, _ = _build_env(tmp_path, single_pass=False, llm=primary, router=router)
    try:
        resp = chat.chat("dtfood", "u_fb", "c_fb", "Yến tươi thố 800g giá bao nhiêu?")
        assert "1.200.000" in resp.answer
        # tool_use_failed fell back to direct RAG on primary (or secondary) WITH grounded_prompt
        all_prompts = primary.captured_system_prompts + fallback.captured_system_prompts
        assert len(all_prompts) >= 1
        assert any("1,200,000đ" in p and "# QUYẾT ĐỊNH TƯ VẤN:" in p for p in all_prompts)
    finally:
        db.close()


def test_small_talk_with_brand_name_dt_food_and_business_exclusions(tmp_path: Path) -> None:
    db, chat, fake_llm = _build_env(tmp_path, single_pass=True)
    try:
        pure_small_talk = (
            "Xin chào shop DT Food ạ.",
            "Hello DT Food.",
            "Hi shop DT Food.",
            "DT Food ơi.",
            "Chào DT Food.",
            "Cảm ơn DT Food nhé.",
        )
        for idx, msg in enumerate(pure_small_talk):
            resp = chat.chat("dtfood", f"u_st_{idx}", f"c_st_{idx}", msg)
            assert "DT Food" in resp.answer or "Siêu Thị DT" in resp.answer
            assert "1,200,000" not in resp.answer and "60,000" not in resp.answer
            prompt_used = fake_llm.captured_system_prompts[-1]
            assert "# LƯỢT CHÀO HỎI" in prompt_used or "# LƯỢT CẢM ƠN / TẠM BIỆT" in prompt_used
            assert "# NGỮ CẢNH SẢN PHẨM ĐÃ XÁC ĐỊNH" not in prompt_used

        # Business questions containing 'DT Food' must NOT be treated as small-talk
        before_biz = len(fake_llm.captured_system_prompts)
        biz_queries = (
            "Xin chào DT Food, cho tôi hỏi giá yến tươi thố 800g.",
            "DT Food có khuyến mãi gì hôm nay?",
            "Chào shop, tôi muốn gặp nhân viên.",
            "DT Food ơi, chính sách giao hàng thế nào?",
        )
        for idx, bq in enumerate(biz_queries):
            resp = chat.chat("dtfood", f"u_biz_{idx}", f"c_biz_{idx}", bq)
            assert resp.answer.strip() != ""
        for p in fake_llm.captured_system_prompts[before_biz:]:
            assert "# LƯỢT CHÀO HỎI" not in p
            assert "# LƯỢT CẢM ƠN / TẠM BIỆT" not in p
    finally:
        db.close()
