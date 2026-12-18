from __future__ import annotations

import logging
import sqlite3

from fastapi.testclient import TestClient

from app.core.logging import mask_sensitive_text
from app.main import create_app


def test_api_key_hashing_rotation_revocation_and_team_isolation(
    make_settings, fake_embeddings, fake_llm
) -> None:
    app = create_app(
        settings=make_settings(enable_google_sheet=True),
        embeddings=fake_embeddings,
        llm=fake_llm,
    )
    with TestClient(app) as c:
        db = c.app.state.db
        order_svc = c.app.state.order_service

        # 1. Ops endpoints require auth
        assert c.get("/v1/metrics").status_code == 401
        assert c.get("/v1/queue/status").status_code == 401
        assert c.get("/v1/orders").status_code == 401

        # 2. Create hashed API key for dtfood -> plaintext NOT in SQLite
        created = c.post(
            "/v1/auth/keys",
            headers={"Authorization": "Bearer key-dtfood"},
            json={"label": "ci-key"},
        )
        assert created.status_code == 201
        raw_key = created.json()["api_key"]
        key_id = created.json()["id"]
        assert raw_key.startswith("dtk_")

        with db._connect() as conn:
            row = conn.execute("SELECT key_hash FROM team_api_keys WHERE id = ?", (key_id,)).fetchone()
            assert row is not None
            assert raw_key not in row["key_hash"]

        # Valid hashed key authenticates dtfood
        assert c.get("/v1/queue/status", headers={"X-API-Key": raw_key}).status_code == 200

        # Rotate key -> old key rejected immediately, new key works
        rotated = c.post(
            f"/v1/auth/keys/{key_id}/rotate",
            headers={"Authorization": "Bearer key-dtfood"},
        )
        assert rotated.status_code == 200
        new_key = rotated.json()["api_key"]
        new_id = rotated.json()["id"]
        assert c.get("/v1/queue/status", headers={"X-API-Key": raw_key}).status_code == 403
        assert c.get("/v1/queue/status", headers={"X-API-Key": new_key}).status_code == 200

        # Revoke new key -> rejected
        assert (
            c.delete(f"/v1/auth/keys/{new_id}", headers={"Authorization": "Bearer key-dtfood"}).status_code
            == 200
        )
        assert c.get("/v1/queue/status", headers={"X-API-Key": new_key}).status_code == 403

        # 3. Team A order & dead-letter isolation from Team B
        res_a = order_svc.create_order_atomic(
            team_id="dtfood",
            user_id="u1",
            conversation_id="c1",
            customer_name="Lê Hải",
            phone_number="0399181878",
            address="Thôn Tân Sơn, xã Tân Định, Khánh Hòa",
            product_name="Yến tươi 800g",
            quantity=1,
            total_amount="1.200.000đ",
            destinations_override=["google_sheet"],
        )
        assert res_a.success and res_a.order_id
        ob_id = res_a.outbox_ids[0]
        with db._connect() as conn:
            conn.execute("UPDATE order_outbox SET status='dead_letter' WHERE id=?", (ob_id,))
            conn.commit()

        # Team B cannot see Team A's order or replay Team A's outbox
        assert c.get("/v1/orders", headers={"Authorization": "Bearer key-team-b"}).json()["orders"] == []
        assert c.get(f"/v1/orders/{res_a.order_id}", headers={"Authorization": "Bearer key-team-b"}).status_code == 404
        assert c.post(f"/v1/orders/outbox/{ob_id}/replay", headers={"Authorization": "Bearer key-team-b"}).status_code == 404

        # Team A CAN see & replay its own dead-letter
        assert c.get(f"/v1/orders/{res_a.order_id}", headers={"Authorization": "Bearer key-dtfood"}).status_code == 200
        assert c.post(f"/v1/orders/outbox/{ob_id}/replay", headers={"Authorization": "Bearer key-dtfood"}).status_code == 200


def test_rate_limit_request_size_health_metrics_and_log_masking(
    make_settings, fake_embeddings, fake_llm, caplog
) -> None:
    # Log masking
    masked = mask_sensitive_text("Bearer dtk_secret123 phone=0399181878 key=gsk_abcdef123456")
    assert "dtk_secret123" not in masked
    assert "0399181878" not in masked
    assert "gsk_abcdef123456" not in masked

    app = create_app(
        settings=make_settings(
            max_request_bytes=256,
            team_rate_limit_per_minute=2,
            groq_api_key="gsk_super_secret_do_not_leak",
        ),
        embeddings=fake_embeddings,
        llm=fake_llm,
    )
    with TestClient(app) as c:
        # Health checks expose no secrets
        h_live = c.get("/health")
        assert h_live.status_code == 200 and h_live.json()["status"] == "ok"

        h_ready = c.get("/health/ready")
        assert h_ready.status_code == 200 and h_ready.json()["status"] == "ready"

        h_prov = c.get("/health/providers")
        assert h_prov.status_code == 200
        assert "gsk_super_secret_do_not_leak" not in h_prov.text

        # Oversized request rejected with 413
        big_resp = c.post(
            "/v1/chat",
            json={"user_id": "u1", "conversation_id": "c1", "question": "x" * 500},
        )
        assert big_resp.status_code == 413

        # Per-team rate limit: 2 requests succeed for dtfood, 3rd returns 429; team_b unaffected
        assert c.get("/v1/queue/status", headers={"Authorization": "Bearer key-dtfood"}).status_code == 200
        assert c.get("/v1/queue/status", headers={"Authorization": "Bearer key-dtfood"}).status_code == 200
        assert c.get("/v1/queue/status", headers={"Authorization": "Bearer key-dtfood"}).status_code == 429
        assert c.get("/v1/queue/status", headers={"Authorization": "Bearer key-team-b"}).status_code == 200

        # Metrics: estimated_cost is None without pricing config; includes window_hours & sample_count
        metrics_svc = c.app.state.metrics_service
        metrics_svc.record_turn(
            request_id="req1",
            team_id="team_b",
            conversation_id="c1",
            provider="groq",
            model="qwen/qwen3.8-27b",
            latency_ms=42.5,
        )
        m = c.get("/v1/metrics?window_hours=12", headers={"Authorization": "Bearer key-team-b"}).json()
        assert m["window_hours"] == 12.0
        assert m["sample_count"] == 1
        assert m["p50_latency_ms"] == 42.5
        assert m["estimated_cost"] is None
