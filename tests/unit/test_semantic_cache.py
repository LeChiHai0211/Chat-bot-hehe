from __future__ import annotations

import time
from fastapi.testclient import TestClient

from app.main import create_app
from app.services.cache import SemanticAnswerCache
from tests.conftest import FakeDeterministicEmbeddings


def test_semantic_cache_hit_miss_threshold_isolation_ttl_lru() -> None:
    emb = FakeDeterministicEmbeddings(dimension=128)
    cache = SemanticAnswerCache(
        embed_fn=emb.embed_query,
        enabled=True,
        similarity_threshold=0.92,
        ttl_seconds=1,
        maxsize=2,
    )

    q1 = "Yến sào DT Food có nguồn gốc từ đâu?"
    a1 = "Dạ yến sào DT Food được thu hoạch từ nhà yến tại Khánh Hòa, đảm bảo nguyên chất ạ."
    assert cache.store(team_id="dtfood", knowledge_version=1, index_version=1, question=q1, answer=a1) is True

    # Exact hit
    assert cache.lookup(team_id="dtfood", knowledge_version=1, index_version=1, question=q1) == a1

    # Different topic -> below 0.92 threshold -> miss
    assert cache.lookup(team_id="dtfood", knowledge_version=1, index_version=1, question="Cách bảo quản hạt điều?") is None

    # Team isolation: team_b cannot read dtfood cache
    assert cache.lookup(team_id="team_b", knowledge_version=1, index_version=1, question=q1) is None

    # Version invalidation: knowledge_version=2 or index_version=2 misses
    assert cache.lookup(team_id="dtfood", knowledge_version=2, index_version=1, question=q1) is None
    assert cache.lookup(team_id="dtfood", knowledge_version=1, index_version=2, question=q1) is None

    # LRU eviction (maxsize=2)
    cache.store(team_id="dtfood", knowledge_version=1, index_version=1, question="Trẻ 2 tuổi dùng yến được không?", answer="Dạ trẻ từ 1 tuổi trở lên có thể dùng dòng sữa yến trẻ em 70ml ạ.")
    cache.store(team_id="dtfood", knowledge_version=1, index_version=1, question="Sản phẩm có chứng nhận an toàn thực phẩm không?", answer="Dạ sản phẩm đạt chứng nhận ATTP và kiểm nghiệm đầy đủ ạ.")
    st = cache.stats()
    assert st["entries"] == 2
    assert st["evictions"] >= 1

    # TTL expiration
    time.sleep(1.1)
    assert cache.lookup(team_id="dtfood", knowledge_version=1, index_version=1, question="Sản phẩm có chứng nhận an toàn thực phẩm không?") is None


def test_semantic_cache_rejects_pii_orders_prices_and_context_dependent() -> None:
    emb = FakeDeterministicEmbeddings(dimension=128)
    cache = SemanticAnswerCache(embed_fn=emb.embed_query, enabled=True)

    disallowed_questions = [
        "Hạt điều giá bao nhiêu tiền?",
        "Đơn hàng của tôi đang ở đâu?",
        "Số điện thoại của tôi là 0399181878",
        "Giao hàng về 12 Lê Lợi, Phường 1, Tuy Hòa",
        "Shop có khuyến mãi mua 3 tặng 1 không?",
        "Sản phẩm này còn hàng tồn kho không?",
    ]
    for q in disallowed_questions:
        assert cache.store(
            team_id="dtfood",
            knowledge_version=1,
            index_version=1,
            question=q,
            answer="Dạ thông tin chi tiết đây ạ, anh/chị tham khảo nhé.",
        ) is False

    # Context-dependent follow-up must also be rejected
    assert cache.store(
        team_id="dtfood",
        knowledge_version=1,
        index_version=1,
        question="Yến sào có bổ không?",
        answer="Dạ yến sào rất giàu protein và axit amin thiết yếu ạ.",
        has_history_context=True,
    ) is False


def test_semantic_cache_default_off_and_error_fallback(make_settings, fake_embeddings, fake_llm) -> None:
    # 1. Default OFF: never caches, LLM called every time
    app_off = create_app(settings=make_settings(), embeddings=fake_embeddings, llm=fake_llm)
    with TestClient(app_off) as c_off:
        assert c_off.app.state.semantic_cache.enabled is False
        c_off.post("/v1/chat", json={"user_id": "u1", "conversation_id": "c1", "question": "Yến sào có nguồn gốc từ đâu?"})
        c_off.post("/v1/chat", json={"user_id": "u2", "conversation_id": "c2", "question": "Yến sào có nguồn gốc từ đâu?"})
        assert len(fake_llm.calls) >= 2

    # 2. Enabled ON: first call misses (calls LLM), second standalone user hits cache (0 new LLM calls)
    llm_calls_before = len(fake_llm.calls)
    app_on = create_app(
        settings=make_settings(semantic_cache_enabled=True, semantic_cache_threshold=0.92),
        embeddings=fake_embeddings,
        llm=fake_llm,
    )
    with TestClient(app_on) as c_on:
        r1 = c_on.post("/v1/chat", json={"user_id": "u_on_1", "conversation_id": "c_on_1", "question": "Yến sào có nguồn gốc từ đâu?"})
        assert r1.status_code == 200
        calls_after_1 = len(fake_llm.calls)
        assert calls_after_1 > llm_calls_before

        r2 = c_on.post("/v1/chat", json={"user_id": "u_on_2", "conversation_id": "c_on_2", "question": "Yến sào có nguồn gốc từ đâu?"})
        assert r2.status_code == 200
        assert r2.json()["answer"] == r1.json()["answer"]
        assert len(fake_llm.calls) == calls_after_1  # Cache hit skipped LLM!

        stats = c_on.app.state.semantic_cache.stats()
        assert stats["hits"] == 1
        assert stats["approx_ram_bytes"] > 0

        # 3. Cache error resilience: broken embed_fn falls back cleanly to normal RAG/LLM
        c_on.app.state.semantic_cache._embed_fn = lambda _q: (_ for _ in ()).throw(RuntimeError("cache embed boom"))
        r3 = c_on.post("/v1/chat", json={"user_id": "u_on_3", "conversation_id": "c_on_3", "question": "Yến sào có nguồn gốc từ đâu?"})
        assert r3.status_code == 200
        assert len(fake_llm.calls) > calls_after_1
