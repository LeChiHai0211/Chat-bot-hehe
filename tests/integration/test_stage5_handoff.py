from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest

from app.db import Database
from app.main import create_app
from app.services.consultation import (
    ConversationContextManager,
    HandoffService,
    KnowledgeCatalogService,
)
from app.services.queue import MessengerQueueStore
from tests.conftest import FakeToolCallingChatModel


def test_handoff_service_crud_dedup_6part_summary_and_isolation(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "handoff.db"))
    try:
        hs = HandoffService(db=db)

        # 1. Same event_id replayed multiple times while pending_agent -> only 1 handoff
        h1 = hs.create_handoff(
            team_id="dtfood",
            user_id="u_fb_1",
            conversation_id="fb:u_fb_1",
            customer_need="Cần nhân viên báo giá sỉ số 0399181878",
            reason="Khách yêu cầu gặp nhân viên hỗ trợ",
            related_products=[{"name": "DTNest - Yến tươi thố 800g", "sku": "DT-YT800", "spec_unit": "18 Thố/Thùng"}],
            confirmed_info=["Khách hỏi mua 10 thố"],
            open_questions=["Giá chiết khấu đại lý"],
            idempotency_key="mid_event_001",
        )
        assert h1["id"].startswith("HO-")
        assert h1["status"] == "pending_agent"
        assert h1["duplicate"] is False
        assert "0399181878" not in h1["summary"]
        for section in ("1. Thông tin khách hàng:", "2. Nhu cầu khách hàng:", "3. Sản phẩm liên quan:", "4. Thông tin đã xác nhận:", "5. Thông tin còn thiếu / cần kiểm tra:", "6. Lý do chuyển nhân viên:"):
            assert section in h1["summary"]

        h1_dup = hs.create_handoff(
            team_id="dtfood",
            user_id="u_fb_1",
            conversation_id="fb:u_fb_1",
            customer_need="Cần nhân viên báo giá sỉ số 0399181878",
            reason="Khách yêu cầu gặp nhân viên hỗ trợ",
            idempotency_key="mid_event_001",
        )
        assert h1_dup["id"] == h1["id"]
        assert h1_dup["duplicate"] is True

        # 2. Different event_id, different issue -> creates second handoff
        h2 = hs.create_handoff(
            team_id="dtfood",
            user_id="u_fb_1",
            conversation_id="fb:u_fb_1",
            customer_need="Khiếu nại giao thiếu sản phẩm",
            reason="Khiếu nại đơn hàng",
            idempotency_key="mid_event_002",
        )
        assert h2["id"] != h1["id"]

        # 3. Same wording & reason, but DIFFERENT event_id -> creates separate handoff (not merged!)
        h3 = hs.create_handoff(
            team_id="dtfood",
            user_id="u_fb_1",
            conversation_id="fb:u_fb_1",
            customer_need="Cần nhân viên báo giá sỉ số 0399181878",
            reason="Khách yêu cầu gặp nhân viên hỗ trợ",
            idempotency_key="mid_event_003",
        )
        assert h3["id"] not in {h1["id"], h2["id"]}
        assert h3["duplicate"] is False
        assert len(hs.get_customer_handoffs("dtfood", "u_fb_1")) == 3
        assert len(hs.get_pending_handoffs("dtfood")) == 3

        # 4 & 5. Replay same event_id AFTER accepted and AFTER closed -> still returns existing, NO new record!
        acc = hs.update_handoff_status("dtfood", h1["id"], new_status="accepted")
        assert acc is not None and acc["status"] == "accepted"
        replay_acc = hs.create_handoff(
            team_id="dtfood",
            user_id="u_fb_1",
            conversation_id="fb:u_fb_1",
            customer_need="Cần nhân viên báo giá sỉ số 0399181878",
            reason="Khách yêu cầu gặp nhân viên hỗ trợ",
            idempotency_key="mid_event_001",
        )
        assert replay_acc["id"] == h1["id"] and replay_acc["duplicate"] is True and replay_acc["status"] == "accepted"

        closed = hs.update_handoff_status("dtfood", h1["id"], new_status="closed")
        assert closed is not None and closed["status"] == "closed"
        replay_closed = hs.create_handoff(
            team_id="dtfood",
            user_id="u_fb_1",
            conversation_id="fb:u_fb_1",
            customer_need="Cần nhân viên báo giá sỉ số 0399181878",
            reason="Khách yêu cầu gặp nhân viên hỗ trợ",
            idempotency_key="mid_event_001",
        )
        assert replay_closed["id"] == h1["id"] and replay_closed["duplicate"] is True and replay_closed["status"] == "closed"

        # 6. Team isolation: team_b cannot read or update dtfood's handoff
        assert hs.get_handoff("team_b", h1["id"]) is None
        assert hs.get_pending_handoffs("team_b") == []
        assert hs.update_handoff_status("team_b", h1["id"], new_status="accepted") is None
        assert len(hs.get_pending_handoffs("dtfood")) == 2
    finally:
        db.close()


def test_handoff_chat_integration_complaints_db_failure_and_replay(
    make_settings, fake_embeddings, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = FakeToolCallingChatModel()
    app = create_app(
        settings=make_settings(enable_messenger=True, page_access_token="tok"),
        embeddings=fake_embeddings,
        llm=llm,
    )
    with TestClient(app) as c:
        hs: HandoffService = c.app.state.handoff_service
        cm: ConversationContextManager = c.app.state.context_manager
        cat: KnowledgeCatalogService = c.app.state.knowledge_catalog
        cat.upsert_product(
            team_id="dtfood", name="DTNest - Yến tươi thố 800g", sku="DT-YT800",
            product_kind="finished_product", product_line="DTNest", spec_unit="18 Thố/Thùng",
            attributes={"package_form": "thố"}, aliases=["thố 800g"], source_ref="doc#1",
        )

        # 1-4: Human request & complaints (missing product, damaged product, wrong price)
        for idx, msg in enumerate([
            "Cho tôi gặp nhân viên tư vấn",
            "Đơn của tôi bị giao thiếu sản phẩm",
            "Hũ yến nhận được bị hỏng nắp",
            "Shop tính sai giá đơn hàng của tôi",
        ], start=1):
            r = c.post("/v1/chat", json={"user_id": f"u_{idx}", "conversation_id": f"c_{idx}", "question": msg})
            assert r.status_code == 200
            ans = r.json()["answer"]
            assert "HO-" in ans
            assert "đã tiếp nhận" not in ans.lower()
            assert "sẽ gọi ngay" not in ans.lower()

        assert len(hs.get_pending_handoffs("dtfood")) == 4

        # Follow-up message from customer u_1 does NOT auto-close pending_agent handoff
        c.post("/v1/chat", json={"user_id": "u_1", "conversation_id": "c_1", "question": "Alo shop còn đó không?"})
        u1_hoffs = hs.get_customer_handoffs("dtfood", "u_1")
        assert u1_hoffs[0]["status"] == "pending_agent"

        # Context expired TTL still handles handoff safely
        cm.update_context("dtfood", "u_exp", "c_exp", current_topic="DT-YT800")
        with c.app.state.db._connect() as conn:
            conn.execute(
                "UPDATE conversation_contexts SET expires_at = ? WHERE user_id='u_exp'",
                ((datetime.now(timezone.utc) - timedelta(hours=8)).isoformat(),),
            )
            conn.commit()
        r_exp = c.post("/v1/chat", json={"user_id": "u_exp", "conversation_id": "c_exp", "question": "Cho tôi gặp nhân viên"})
        assert r_exp.status_code == 200 and "HO-" in r_exp.json()["answer"]

        # DB failure during create_handoff -> honest error reply, no crash, does NOT claim success
        def _boom(**kwargs: Any):
            raise RuntimeError("SQLite disk full")

        monkeypatch.setattr(hs, "create_handoff", _boom)
        r_err = c.post("/v1/chat", json={"user_id": "u_err", "conversation_id": "c_err", "question": "Cho tôi gặp nhân viên"})
        assert r_err.status_code == 200
        assert "HO-" not in r_err.json()["answer"]
        assert "chưa tạo được phiếu" in r_err.json()["answer"].lower()

        # Messenger duplicate webhook replay does not create duplicate handoff
        store: MessengerQueueStore = c.app.state.messenger_queue_store
        ins1, _ = store.enqueue(team_id="dtfood", sender_id="fb_h1", mid="mid_ho_1", meta_timestamp=100, payload={"text": "Cho tôi gặp nhân viên"})
        ins2, _ = store.enqueue(team_id="dtfood", sender_id="fb_h1", mid="mid_ho_1", meta_timestamp=100, payload={"text": "Cho tôi gặp nhân viên"})
        assert ins1 is True and ins2 is False
