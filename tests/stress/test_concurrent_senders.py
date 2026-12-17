from __future__ import annotations

import math
from pathlib import Path
import threading
import time
import tracemalloc
from typing import Any

import pytest

from app.config import Settings
from app.db import Database
from app.services.backup_service import BackupService
from app.services.chat_service import ChatService
from app.services.knowledge_service import KnowledgeService
from app.services.orders import OrderOutboxWorker, OrderService
from app.services.providers.order_sink import (
    OrderDeliveryResult,
    OrderSink,
    OrderSinkCapabilities,
)
from app.services.queue import MessengerDispatcher, MessengerQueueStore, MessengerQueueWorker
from app.services.rag_service import RAGService
from tests.conftest import FakeDeterministicEmbeddings, FakeToolCallingChatModel


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = (len(sorted_vals) - 1) * pct
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] * (1 - (idx - lo)) + sorted_vals[hi] * (idx - lo)


class _FakeOutboxSink(OrderSink):
    def __init__(self) -> None:
        self._caps = OrderSinkCapabilities(
            provider_name="fake_sink",
            destination_name="google_sheet",
            supports_idempotency=True,
            supports_lookup=True,
        )
        self.delivered_keys: list[str] = []
        self._lock = threading.Lock()

    @property
    def capabilities(self) -> OrderSinkCapabilities:
        return self._caps

    def send_order(self, order_payload: dict[str, Any], *, idempotency_key: str) -> OrderDeliveryResult:
        with self._lock:
            self.delivered_keys.append(idempotency_key)
        return OrderDeliveryResult(success=True, external_ref=idempotency_key)


@pytest.mark.parametrize("num_senders", [10, 50, 100])
def test_stress_concurrent_senders_messenger_queue(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    num_senders: int,
) -> None:
    db_path = tmp_path / f"stress_{num_senders}.db"
    faiss_dir = tmp_path / f"faiss_{num_senders}"
    db = Database(str(db_path))
    try:
        settings = Settings(
            _env_file=None,
            app_env="test",
            db_path=str(db_path),
            faiss_dir=str(faiss_dir),
            groq_api_key="fake-key",
            page_access_token="fake-page-token",
            messenger_sync_drain_in_test=True,
            messenger_max_concurrency=8,
        )
        rag = RAGService(
            db=db,
            faiss_dir=str(faiss_dir),
            embedding_model="mini",
            embeddings=FakeDeterministicEmbeddings(dimension=64),
        )
        ks = KnowledgeService(db=db, rag_service=rag, data_dir=str(tmp_path / "data"), default_team_id="dtfood")
        db.create_knowledge_item(
            team_id="dtfood",
            title="Yến sào 70ml",
            content="Yến chưng hũ 70ml bổ dưỡng.",
            item_type="document",
        )
        rag.rebuild_team_index("dtfood")

        cs = ChatService(
            db=db,
            knowledge_service=ks,
            rag_service=rag,
            settings=settings,
            llm=FakeToolCallingChatModel(),
        )
        store = MessengerQueueStore(db, debounce_seconds=0.0, grace_period_seconds=0.0)

        latencies_ms: list[float] = []
        lat_lock = threading.Lock()
        active_per_sender: dict[str, int] = {}
        sender_overlap_violations = 0
        sender_lock = threading.Lock()

        class _FakeResp:
            status_code = 200
            text = "ok"

        def _fake_post(url: str, params=None, json=None, headers=None, timeout=15):
            return _FakeResp()

        monkeypatch.setattr("app.services.integrations.messenger.requests.post", _fake_post)

        dispatcher = MessengerDispatcher(settings, cs)
        orig_dispatch = dispatcher.dispatch_batch

        def _instrumented_dispatch(batch: list[dict[str, Any]]) -> None:
            nonlocal sender_overlap_violations
            sid = str(batch[0]["sender_id"])
            t_start = time.perf_counter()
            with sender_lock:
                active_per_sender[sid] = active_per_sender.get(sid, 0) + 1
                if active_per_sender[sid] > 1:
                    sender_overlap_violations += 1
            try:
                orig_dispatch(batch)
            finally:
                with sender_lock:
                    active_per_sender[sid] -= 1
                with lat_lock:
                    latencies_ms.append((time.perf_counter() - t_start) * 1000.0)

        dispatcher.dispatch_batch = _instrumented_dispatch  # type: ignore[method-assign]

        # Enqueue 2 messages per sender (20 / 100 / 200 total messages)
        msgs_per_sender = 2
        total_msgs = num_senders * msgs_per_sender
        tracemalloc.start()
        t0 = time.perf_counter()

        for i in range(num_senders):
            for j in range(msgs_per_sender):
                store.enqueue(
                    team_id="dtfood",
                    sender_id=f"sender_{i}",
                    mid=f"mid_{i}_{j}",
                    meta_timestamp=1000 + j,
                    payload={"text": "Yến sào 70ml có tác dụng gì?" if j == 0 else "Dùng hàng ngày được không?"},
                )

        max_queue_depth = store.get_status_summary("dtfood")["counts"].get("pending", 0)
        worker = MessengerQueueWorker(store, dispatcher, max_concurrency=8, poll_interval_seconds=0.01)
        worker.start()
        try:
            deadline = time.monotonic() + 30.0
            while time.monotonic() < deadline:
                summary = store.get_status_summary("dtfood")["counts"]
                if summary.get("completed", 0) == total_msgs:
                    break
                time.sleep(0.02)
        finally:
            worker.stop()

        elapsed_s = time.perf_counter() - t0
        _, peak_ram_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        summary = store.get_status_summary("dtfood")["counts"]
        completed = summary.get("completed", 0)
        dead_letters = summary.get("dead_letter", 0)
        assert completed == total_msgs
        assert dead_letters == 0
        assert sender_overlap_violations == 0

        sorted_lat = sorted(latencies_ms)
        p50 = _percentile(sorted_lat, 0.50)
        p95 = _percentile(sorted_lat, 0.95)
        p99 = _percentile(sorted_lat, 0.99)
        throughput = total_msgs / elapsed_s if elapsed_s > 0 else 0.0

        print(
            f"[STRESS senders={num_senders} msgs={total_msgs}] "
            f"throughput={throughput:.1f} msg/s p50={p50:.1f}ms p95={p95:.1f}ms p99={p99:.1f}ms "
            f"max_queue_depth={max_queue_depth} peak_py_ram={peak_ram_bytes / (1024 * 1024):.2f}MB"
        )
    finally:
        db.close()


def test_stress_50_continuous_orders_and_post_stress_backup_restore(tmp_path: Path) -> None:
    db_path = tmp_path / "stress_orders.db"
    faiss_dir = tmp_path / "faiss_orders"
    backups_dir = tmp_path / "backups"
    emb = FakeDeterministicEmbeddings(dimension=64)

    db = Database(str(db_path))
    try:
        settings = Settings(
            _env_file=None,
            app_env="production",
            db_path=str(db_path),
            faiss_dir=str(faiss_dir),
            enable_google_sheet=True,
            order_sink_provider="google_sheet",
        )
        rag = RAGService(db=db, faiss_dir=str(faiss_dir), embedding_model="mini", embeddings=emb)
        db.create_knowledge_item(team_id="dtfood", title="Yến 800g", content="Yến tươi thố 800g", item_type="document")
        rag.rebuild_team_index("dtfood")

        orders = OrderService(db, settings)
        for i in range(50):
            res = orders.create_order_atomic(
                team_id="dtfood",
                user_id=f"u_{i}",
                conversation_id=f"c_{i}",
                customer_name=f"Khách {i}",
                phone_number="0399181878",
                address="Thôn Tân Sơn, xã Tân Định, Khánh Hòa",
                product_name="Yến tươi thố 800g",
                quantity=1 + (i % 3),
                total_amount="1.200.000đ",
                payment_method="COD",
            )
            assert res.success is True

        fake_sink = _FakeOutboxSink()
        worker = OrderOutboxWorker(db, {"google_sheet": fake_sink}, poll_interval_seconds=0.05)
        processed = worker.process_once(limit=100)
        assert processed == 50
        assert len(fake_sink.delivered_keys) == 50
        assert len(set(fake_sink.delivered_keys)) == 50  # Zero duplicates

        all_orders = orders.list_orders_with_outbox("dtfood", limit=100)
        assert len(all_orders) == 50
        assert all(o["sync_status"] == "synced" for o in all_orders)

        backup_svc = BackupService(db=db, rag_service=rag, backups_dir=str(backups_dir))
        manifest = backup_svc.create_backup(backup_id="post_stress")
        assert manifest["teams"]["dtfood"]["faiss_copied"] is True
    finally:
        db.close()

    restore_dir = tmp_path / "restored_stress"
    res = BackupService.restore_backup(
        backups_dir / "post_stress",
        target_db_path=restore_dir / "chatbot.db",
        target_faiss_dir=restore_dir / "faiss",
        embeddings=emb,
    )
    assert res["integrity_check"] == "ok"
    r_db = Database(str(restore_dir / "chatbot.db"))
    try:
        r_orders = OrderService(r_db, Settings(_env_file=None, app_env="production", db_path=str(restore_dir / "chatbot.db")))
        assert len(r_orders.list_orders_with_outbox("dtfood", limit=100)) == 50
    finally:
        r_db.close()
