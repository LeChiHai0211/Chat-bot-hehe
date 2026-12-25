from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
from pathlib import Path
from typing import Any

import pytest
import requests

from app.config import Settings
from app.db import Database
from app.schemas import KnowledgeCreate
from app.services.cache import SemanticAnswerCache
from app.services.chat_service import ChatService
from app.services.integrations.google_sheet import WebhookOrderSink
from app.services.knowledge_service import KnowledgeService
from app.services.llm_router import LLMCandidate, LLMRouter
from app.services.metrics_service import MetricsService
from app.services.orders import OrderDraftService
from app.services.providers.llm import LLMCapabilities
from app.services.rag_service import RAGService
from tests.conftest import FakeDeterministicEmbeddings, FakeToolCallingChatModel


def test_webhook_order_sink_headers_hmac_and_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[dict[str, Any]] = []
    next_status = [200]

    class _FakeResp:
        def __init__(self, status_code: int) -> None:
            self.status_code = status_code

    def _fake_session_post(self, url: str, data: bytes, headers: dict[str, str], timeout: float) -> _FakeResp:
        captured.append({"url": url, "data": data, "headers": headers, "timeout": timeout})
        return _FakeResp(next_status[0])

    monkeypatch.setattr(requests.Session, "post", _fake_session_post)

    secret = "whsec_test_123"
    sink = WebhookOrderSink(
        webhook_url="https://orders.example.com/hook",
        webhook_secret=secret,
        timeout_seconds=5.0,
    )
    payload = {"order_id": "DT-20261216-ABCD1234", "total_amount": "1200000"}
    res_ok = sink.send_order(payload, idempotency_key="DT-20261216-ABCD1234:webhook")
    assert res_ok.success is True
    assert len(captured) == 1
    hdrs = captured[0]["headers"]
    assert hdrs["Idempotency-Key"] == "DT-20261216-ABCD1234:webhook"
    expected_sig = "sha256=" + hmac.new(
        secret.encode("utf-8"),
        captured[0]["data"],
        hashlib.sha256,
    ).hexdigest()
    assert hmac.compare_digest(hdrs["X-Webhook-Signature"], expected_sig)

    # 409 conflict -> already_delivered=True
    next_status[0] = 409
    res_dup = sink.send_order(payload, idempotency_key="DT-20261216-ABCD1234:webhook")
    assert res_dup.success is True and res_dup.already_delivered is True

    # 500 server error -> retryable=True; 400 bad request -> retryable=False
    next_status[0] = 500
    res_500 = sink.send_order(payload, idempotency_key="k1")
    assert res_500.success is False and res_500.retryable is True

    next_status[0] = 400
    res_400 = sink.send_order(payload, idempotency_key="k2")
    assert res_400.success is False and res_400.retryable is False


def test_order_draft_ttl_cleanup_and_team_isolation(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "drafts.db"))
    try:
        drafts = OrderDraftService(db, default_ttl_hours=6.0)
        drafts.upsert_draft("dtfood", "u1", "c_active", {"product_name": "Yến 800g"})
        drafts.upsert_draft("team_b", "u2", "c_team_b", {"product_name": "Hạt điều"})
        drafts.upsert_draft("dtfood", "u3", "c_expired", {"product_name": "Yến hũ 70ml"})

        # Force c_expired past 6h TTL in temp SQLite DB
        expired_iso = (datetime.now(timezone.utc) - timedelta(hours=7)).isoformat()
        with db._lock:
            conn = db._connect()
            try:
                conn.execute(
                    "UPDATE order_drafts SET expires_at = ? WHERE team_id = 'dtfood' AND conversation_id = 'c_expired'",
                    (expired_iso,),
                )
                conn.commit()
            finally:
                db._close_conn(conn)

        assert drafts.get_draft("dtfood", "u1", "c_active") is not None
        assert drafts.get_draft("team_b", "u2", "c_team_b") is not None
        assert drafts.get_draft("dtfood", "u3", "c_expired") is None

        deleted = drafts.cleanup_expired_drafts()
        assert deleted == 1
        assert drafts.get_draft("dtfood", "u1", "c_active") is not None
        assert drafts.get_draft("team_b", "u2", "c_team_b") is not None
    finally:
        db.close()


def test_llm_router_fallback_metrics_and_cache_team_invalidation(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "metrics_fb.db"))
    try:
        settings = Settings(
            _env_file=None,
            app_env="test",
            db_path=str(tmp_path / "metrics_fb.db"),
            faiss_dir=str(tmp_path / "faiss"),
            groq_api_key="fake",
            llm_provider="groq",
            groq_model="primary-model",
            semantic_cache_enabled=True,
        )
        emb = FakeDeterministicEmbeddings(dimension=64)
        rag = RAGService(db=db, faiss_dir=str(tmp_path / "faiss"), embedding_model="mini", embeddings=emb)
        sem_cache = SemanticAnswerCache(embed_fn=emb.embed_query, enabled=True)
        ks = KnowledgeService(
            db=db,
            rag_service=rag,
            data_dir=str(tmp_path / "data"),
            default_team_id="dtfood",
            semantic_cache=sem_cache,
        )
        metrics = MetricsService(db=db, enabled=True)

        class _FailingPrimaryLLM(FakeToolCallingChatModel):
            def _generate(self, messages, stop=None, run_manager=None, **kwargs):
                raise RuntimeError("503 service unavailable")

        fallback_llm = FakeToolCallingChatModel()
        router = LLMRouter(
            [
                LLMCandidate(
                    provider_name="groq",
                    model_name="primary-model",
                    capabilities=LLMCapabilities(provider_name="groq", model_name="primary-model", supports_tool_calling=True),
                    model_factory=lambda: _FailingPrimaryLLM(),
                ),
                LLMCandidate(
                    provider_name="openai_compatible",
                    model_name="fallback-model",
                    capabilities=LLMCapabilities(provider_name="openai_compatible", model_name="fallback-model", supports_tool_calling=True),
                    model_factory=lambda: fallback_llm,
                ),
            ],
            max_retries=0,
            sleep_fn=lambda _s: None,
        )

        cs = ChatService(
            db=db,
            knowledge_service=ks,
            rag_service=rag,
            settings=settings,
            llm=fallback_llm,
            llm_router=router,
            metrics_service=metrics,
            semantic_cache=sem_cache,
        )

        # 1. Main agent flow hits primary 503 -> falls back to openai_compatible:fallback-model
        res1 = cs.chat("dtfood", "u1", "c_fb", "Yến sào có nguồn gốc từ đâu?")
        assert res1.answer

        # 2. Early-return small-talk flow also records fallback metrics (1 row per request)
        res2 = cs.chat("dtfood", "u1", "c_small", "xin chào shop")
        assert res2.answer

        with db._connect() as conn:
            rows = conn.execute(
                "SELECT conversation_id, provider, model, fallback_used FROM chat_metrics ORDER BY id ASC"
            ).fetchall()
        assert len(rows) == 2
        for r in rows:
            assert r["provider"] == "openai_compatible"
            assert r["model"] == "fallback-model"
            assert int(r["fallback_used"]) == 1

        # 3. M-2: KnowledgeService update/delete invalidates ONLY that team's semantic cache entries immediately
        # (PARTIAL_ANSWER is intentionally not cached; store 2 dtfood + 1 team_b entries -> 3 total)
        sem_cache.store(team_id="dtfood", knowledge_version=1, index_version=0, question="Yến sào có nguồn gốc từ đâu?", answer="Yến sào DT Food từ Khánh Hòa ạ.")
        sem_cache.store(team_id="dtfood", knowledge_version=1, index_version=0, question="Yến có bổ không?", answer="Dạ rất bổ dưỡng ạ.")
        sem_cache.store(team_id="team_b", knowledge_version=1, index_version=0, question="Cà phê có thơm không?", answer="Dạ rất thơm ngon ạ.")
        assert sem_cache.stats()["entries"] == 3

        ks.create_item("dtfood", KnowledgeCreate(title="Mới", content="Nội dung mới", item_type="document"), sync_index=False)
        assert sem_cache.stats()["entries"] == 1
        assert sem_cache.lookup(team_id="team_b", knowledge_version=1, index_version=0, question="Cà phê có thơm không?") == "Dạ rất thơm ngon ạ."
    finally:
        db.close()
