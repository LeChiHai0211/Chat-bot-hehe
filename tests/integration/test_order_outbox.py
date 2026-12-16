from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import sys
import time
from types import SimpleNamespace
from pathlib import Path
from typing import Any

import pytest

from app.config import Settings
from app.db import Database
from app.services.integrations.google_sheet import GoogleSheetOrderSink
from app.services.orders import OrderDraftService, OrderOutboxWorker, OrderService
from app.services.providers.order_sink import (
    OrderDeliveryResult,
    OrderSink,
    OrderSinkCapabilities,
)


class _StubSink(OrderSink):
    def __init__(self, name: str, handler: Any) -> None:
        self._caps = OrderSinkCapabilities(
            provider_name=name,
            destination_name=name,
            supports_idempotency=True,
            supports_lookup=True,
        )
        self._handler = handler
        self.calls: list[tuple[dict[str, Any], str]] = []

    @property
    def capabilities(self) -> OrderSinkCapabilities:
        return self._caps

    def send_order(self, order_payload: dict[str, Any], *, idempotency_key: str) -> OrderDeliveryResult:
        self.calls.append((order_payload, idempotency_key))
        return self._handler(order_payload, idempotency_key)


def test_atomic_order_creation_and_rollback_on_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = Database(str(tmp_path / "orders.db"))
    try:
        settings = Settings(
            _env_file=None,
            app_env="production",
            db_path=str(tmp_path / "orders.db"),
            enable_google_sheet=True,
            order_sink_provider="both",
            order_webhook_url="https://example.com/hook",
        )
        drafts = OrderDraftService(db)
        orders = OrderService(db, settings)

        drafts.upsert_draft("dtfood", "u1", "c1", {"product_name": "Yến tươi thố 800g", "quantity": 2})
        assert drafts.get_draft("dtfood", "u1", "c1") is not None

        # Simulate SQL failure mid-transaction -> entire tx must roll back (no order, no outbox, draft stays open)
        orig_json_dumps = json.dumps

        def _boom(*args: Any, **kwargs: Any) -> str:
            raise RuntimeError("Simulated crash before outbox insert")

        monkeypatch.setattr(json, "dumps", _boom)
        with pytest.raises(RuntimeError, match="Simulated crash"):
            orders.create_order_atomic(
                team_id="dtfood",
                user_id="u1",
                conversation_id="c1",
                customer_name="Lê Hải",
                phone_number="0399181878",
                address="Thôn Tân Sơn, xã Tân Định, Khánh Hòa",
                product_name="Yến tươi thố 800g",
                quantity=2,
                total_amount="2.400.000đ",
                payment_method="COD",
            )
        monkeypatch.setattr(json, "dumps", orig_json_dumps)

        assert orders.list_orders_with_outbox("dtfood") == []
        assert drafts.get_draft("dtfood", "u1", "c1") is not None

        # Now succeed -> orders + 2 outbox rows + draft closed atomically
        res = orders.create_order_atomic(
            team_id="dtfood",
            user_id="u1",
            conversation_id="c1",
            customer_name="Lê Hải",
            phone_number="0399181878",
            address="Thôn Tân Sơn, xã Tân Định, Khánh Hòa",
            product_name="Yến tươi thố 800g",
            quantity=2,
            total_amount="2.400.000đ",
            payment_method="COD",
        )
        assert res.success is True and res.order_id is not None
        assert len(res.outbox_ids) == 2
        assert drafts.get_draft("dtfood", "u1", "c1") is None

        rec = orders.get_order_with_outbox("dtfood", res.order_id)
        assert rec is not None
        assert len(rec["outbox"]) == 2
        assert {o["idempotency_key"] for o in rec["outbox"]} == {
            f"{res.order_id}:google_sheet",
            f"{res.order_id}:webhook",
        }
    finally:
        db.close()


def test_crash_after_sheet_write_dedup_via_madonhang(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    creds = tmp_path / "creds.json"
    creds.write_text("{}", encoding="utf-8")
    db = Database(str(tmp_path / "crash_sheet.db"))
    try:
        settings = Settings(
            _env_file=None,
            app_env="production",
            db_path=str(tmp_path / "crash_sheet.db"),
            enable_google_sheet=True,
            google_sheet_id="sheet-1",
            google_credentials_path=str(creds),
            order_sink_provider="google_sheet",
        )
        orders = OrderService(db, settings)
        res = orders.create_order_atomic(
            team_id="dtfood",
            user_id="u1",
            conversation_id="c1",
            customer_name="Lê Hải",
            phone_number="0399181878",
            address="Thôn Tân Sơn, xã Tân Định, Khánh Hòa",
            product_name="Yến tươi thố 800g",
            quantity=1,
            total_amount="1.200.000đ",
            payment_method="COD",
        )
        assert res.success and res.order_id

        # Mock gspread worksheet with 9 legacy headers -> auto adds col 10 MaDonHang and tracks rows
        sheet_rows: list[list[Any]] = [
            ["Thời gian", "Họ tên", "Số điện thoại", "Địa chỉ", "Sản phẩm", "Số lượng", "Tổng tiền", "Phương thức thanh toán", "Trạng thái"]
        ]

        class _FakeWS:
            def row_values(self, row: int) -> list[Any]:
                return list(sheet_rows[row - 1])

            def update_cell(self, r: int, c: int, val: Any) -> None:
                while len(sheet_rows[r - 1]) < c:
                    sheet_rows[r - 1].append("")
                sheet_rows[r - 1][c - 1] = val

            def col_values(self, col: int) -> list[Any]:
                return [row[col - 1] if len(row) >= col else "" for row in sheet_rows]

            def append_row(self, row_data: list[Any], value_input_option: str = "USER_ENTERED") -> None:
                sheet_rows.append(list(row_data))

        fake_ws = _FakeWS()
        fake_gspread = SimpleNamespace(
            service_account=lambda filename: SimpleNamespace(
                open_by_key=lambda key: SimpleNamespace(worksheet=lambda name: fake_ws)
            ),
            exceptions=SimpleNamespace(WorksheetNotFound=RuntimeError),
        )
        monkeypatch.setitem(sys.modules, "gspread", fake_gspread)

        sink = GoogleSheetOrderSink(sheet_id="sheet-1", credentials_path=str(creds))
        worker1 = OrderOutboxWorker(db, {"google_sheet": sink}, worker_id="w1", lease_seconds=0.1)

        # Simulate: w1 claims row, writes to Google Sheet, then crashes BEFORE marking delivered
        claimed = worker1.claim_next()
        assert claimed is not None
        payload = json.loads(claimed["payload_json"])
        delivery = sink.send_order(payload, idempotency_key=claimed["idempotency_key"])
        assert delivery.success is True
        assert len(sheet_rows) == 2
        assert sheet_rows[0][9] == "MaDonHang"
        assert sheet_rows[1][9] == res.order_id

        # Lease expires -> w2 starts up after crash, recovers lease, checks MaDonHang, and marks delivered WITHOUT duplicating
        time.sleep(0.15)
        worker2 = OrderOutboxWorker(db, {"google_sheet": sink}, worker_id="w2", lease_seconds=30.0)
        worker2.process_once(limit=5)
        assert len(sheet_rows) == 2  # NO duplicate row!

        rec = orders.get_order_with_outbox("dtfood", res.order_id)
        assert rec is not None
        assert rec["sync_status"] == "synced"
        assert rec["outbox"][0]["status"] == "delivered"

        # Old worker returning after lease expiration cannot overwrite w2's delivered state
        assert worker1._finalize_claimed(
            outbox_id=int(claimed["id"]),
            order_id=res.order_id,
            new_status="retry",
            last_error="stale error",
        ) is False
        rec_after = orders.get_order_with_outbox("dtfood", res.order_id)
        assert rec_after["outbox"][0]["status"] == "delivered"
    finally:
        db.close()


def test_concurrent_workers_independent_sinks_dead_letter_and_replay(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "concurrent_outbox.db"))
    try:
        settings = Settings(
            _env_file=None,
            app_env="production",
            db_path=str(tmp_path / "concurrent_outbox.db"),
            enable_google_sheet=True,
            order_sink_provider="both",
            order_webhook_url="https://example.com/hook",
        )
        orders = OrderService(db, settings)
        res = orders.create_order_atomic(
            team_id="dtfood",
            user_id="u1",
            conversation_id="c1",
            customer_name="Lê Hải",
            phone_number="0399181878",
            address="Thôn Tân Sơn, xã Tân Định, Khánh Hòa",
            product_name="Yến tươi thố 800g",
            quantity=3,
            total_amount="3.600.000đ",
            payment_method="Chuyển khoản",
        )
        assert res.success and res.order_id

        # 1. Two workers concurrently claiming the same outbox -> each row claimed at most once
        w1 = OrderOutboxWorker(db, {}, worker_id="w1")
        w2 = OrderOutboxWorker(db, {}, worker_id="w2")
        with ThreadPoolExecutor(max_workers=2) as pool:
            c1 = pool.submit(w1.claim_next)
            c2 = pool.submit(w2.claim_next)
            r1, r2 = c1.result(), c2.result()
        assert r1 is not None and r2 is not None
        assert r1["id"] != r2["id"]

        # Reset both back to pending via expired lease test
        with db._lock:
            conn = db._connect()
            try:
                conn.execute("UPDATE order_outbox SET status='pending', attempt_count=0, lease_owner=NULL")
                conn.commit()
            finally:
                db._close_conn(conn)

        # 2. Both mode: webhook succeeds while google_sheet permanently fails -> dead_letter + partial sync_status
        gs_fail = True

        def _gs_handler(_p: dict[str, Any], _k: str) -> OrderDeliveryResult:
            if gs_fail:
                return OrderDeliveryResult(success=False, retryable=False, error="Sheet permission 403")
            return OrderDeliveryResult(success=True, external_ref="ok")

        wh_sink = _StubSink("webhook", lambda _p, k: OrderDeliveryResult(success=True, external_ref=k))
        gs_sink = _StubSink("google_sheet", _gs_handler)

        worker = OrderOutboxWorker(db, {"google_sheet": gs_sink, "webhook": wh_sink}, base_backoff_seconds=0.01)
        worker.process_once(limit=10)

        rec = orders.get_order_with_outbox("dtfood", res.order_id)
        assert rec["sync_status"] == "partial"
        by_dest = {o["destination"]: o for o in rec["outbox"]}
        assert by_dest["webhook"]["status"] == "delivered"
        assert by_dest["google_sheet"]["status"] == "dead_letter"
        assert len(wh_sink.calls) == 1

        # 3. Replay dead-letter after fixing Sheet -> synced without re-sending webhook
        gs_fail = False
        replayed = worker.replay_dead_letter("dtfood", int(by_dest["google_sheet"]["id"]))
        assert replayed is True
        worker.process_once(limit=10)

        rec2 = orders.get_order_with_outbox("dtfood", res.order_id)
        assert rec2["sync_status"] == "synced"
        assert len(wh_sink.calls) == 1  # Webhook NOT re-sent!
    finally:
        db.close()


def test_slow_google_sheet_does_not_delay_production_order_response(tmp_path: Path) -> None:
    creds = tmp_path / "creds.json"
    creds.write_text("{}", encoding="utf-8")
    db = Database(str(tmp_path / "prod_fast.db"))
    try:
        settings = Settings(
            _env_file=None,
            app_env="production",
            db_path=str(tmp_path / "prod_fast.db"),
            enable_google_sheet=True,
            google_sheet_id="sheet-1",
            google_credentials_path=str(creds),
            order_sync_dispatch_in_test=False,
        )
        orders = OrderService(db, settings)
        t0 = time.perf_counter()
        res = orders.create_order_atomic(
            team_id="dtfood",
            user_id="u1",
            conversation_id="c1",
            customer_name="Lê Hải",
            phone_number="0399181878",
            address="Thôn Tân Sơn, xã Tân Định, Khánh Hòa",
            product_name="Yến tươi thố 800g",
            quantity=1,
            total_amount="1.200.000đ",
            payment_method="COD",
        )
        elapsed = time.perf_counter() - t0
        assert res.success is True
        assert elapsed < 0.5
        rec = orders.get_order_with_outbox("dtfood", res.order_id)
        assert rec["sync_status"] == "pending"
    finally:
        db.close()
