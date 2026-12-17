from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import logging
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from app.config import Settings
from app.db import Database
from app.services.queue import (
    MessengerDispatcher,
    MessengerQueueStore,
    MessengerQueueWorker,
    split_messenger_text,
)


def test_dedup_fifo_tiebreaker_and_late_arrival(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    db = Database(str(tmp_path / "mq.db"))
    try:
        store = MessengerQueueStore(db, debounce_seconds=3.0, grace_period_seconds=1.5, max_wait_seconds=8.0)

        # Duplicate mid rejected by SQLite UNIQUE(team_id, mid)
        ins1, late1 = store.enqueue(team_id="dtfood", sender_id="s1", mid="m1", meta_timestamp=2000, payload={"text": "tin 2"})
        ins_dup, _ = store.enqueue(team_id="dtfood", sender_id="s1", mid="m1", meta_timestamp=2000, payload={"text": "tin 2"})
        assert ins1 is True and late1 is False
        assert ins_dup is False

        # Out-of-order within window (1000 arrives after 2000) + equal timestamp tie-breaker (2000)
        store.enqueue(team_id="dtfood", sender_id="s1", mid="m0", meta_timestamp=1000, payload={"text": "tin 1"})
        store.enqueue(team_id="dtfood", sender_id="s1", mid="m2", meta_timestamp=2000, payload={"text": "tin 3"})

        batch = store.claim_next_sender_batch(worker_id="w1", ignore_debounce=True)
        assert [b["mid"] for b in batch] == ["m0", "m1", "m2"]
        assert store.complete_batch(ids=[int(b["id"]) for b in batch], worker_id="w1") is True

        # Late arrival after watermark (meta_ts=1500 < max completed 2000)
        with caplog.at_level(logging.WARNING):
            ins_late, is_late = store.enqueue(
                team_id="dtfood",
                sender_id="s1",
                mid="m_late",
                meta_timestamp=1500,
                payload={"text": "tin den muon"},
            )
        assert ins_late is True and is_late is True
        assert any("Late-arrival Messenger webhook" in r.message for r in caplog.records)
    finally:
        db.close()


def test_debounce_grace_and_max_wait_cap(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "debounce.db"))
    try:
        store = MessengerQueueStore(db, debounce_seconds=3.0, grace_period_seconds=1.5, max_wait_seconds=8.0)
        t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

        store.enqueue(team_id="dtfood", sender_id="s1", mid="m1", meta_timestamp=1000, payload={"text": "a"}, received_at=t0.isoformat())
        # At +2.0s (< 3.0s debounce): not ready
        assert store.claim_next_sender_batch(worker_id="w1", now_dt=t0 + timedelta(seconds=2)) == []

        # New message at +2.5s resets quiet timer, so at +4.0s (quiet=1.5s < 3.0s): still waiting
        store.enqueue(team_id="dtfood", sender_id="s1", mid="m2", meta_timestamp=2000, payload={"text": "b"}, received_at=(t0 + timedelta(seconds=2.5)).isoformat())
        assert store.claim_next_sender_batch(worker_id="w1", now_dt=t0 + timedelta(seconds=4)) == []

        # Continuous typing at +7.5s, checked at +8.1s (quiet=0.6s < 3.0s, BUT total >= 8.0s max cap!): MUST claim
        store.enqueue(team_id="dtfood", sender_id="s1", mid="m3", meta_timestamp=3000, payload={"text": "c"}, received_at=(t0 + timedelta(seconds=7.5)).isoformat())
        batch = store.claim_next_sender_batch(worker_id="w1", now_dt=t0 + timedelta(seconds=8.1))
        assert [b["mid"] for b in batch] == ["m1", "m2", "m3"]
    finally:
        db.close()


def test_concurrent_claim_per_sender_single_flight_and_lease_recovery(tmp_path: Path) -> None:
    db_path = str(tmp_path / "lease.db")
    db = Database(db_path)
    try:
        store1 = MessengerQueueStore(db, debounce_seconds=0.0, grace_period_seconds=0.0, lease_seconds=0.1)
        store1.enqueue(team_id="dtfood", sender_id="s1", mid="m1", meta_timestamp=100, payload={"text": "hello"})

        # Two workers race to claim the same sender -> only 1 succeeds
        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(store1.claim_next_sender_batch, worker_id="w1", ignore_debounce=True)
            f2 = pool.submit(store1.claim_next_sender_batch, worker_id="w2", ignore_debounce=True)
            b1, b2 = f1.result(), f2.result()
        assert (len(b1) == 1 and len(b2) == 0) or (len(b1) == 0 and len(b2) == 1)

        winner_id = "w1" if b1 else "w2"
        claimed_ids = [int(x["id"]) for x in (b1 or b2)]

        # Second message arrives for s1 while s1 is processing -> must NOT be claimed concurrently!
        store1.enqueue(team_id="dtfood", sender_id="s1", mid="m2", meta_timestamp=200, payload={"text": "next"})
        assert store1.claim_next_sender_batch(worker_id="w_other", ignore_debounce=True) == []

        # Simulate crash of winner -> wait for lease expiration -> restart DB/store -> recover & claim
        time.sleep(0.15)
    finally:
        db.close()

    db2 = Database(db_path)
    try:
        store2 = MessengerQueueStore(db2, debounce_seconds=0.0, grace_period_seconds=0.0, lease_seconds=30.0)
        recovered = store2.recover_expired_leases()
        assert recovered == 1

        batch2 = store2.claim_next_sender_batch(worker_id="w_recovered", ignore_debounce=True)
        assert [b["mid"] for b in batch2] == ["m1", "m2"]
        assert store2.complete_batch(ids=[int(b["id"]) for b in batch2], worker_id="w_recovered") is True

        # Old worker returning after lease expiration CANNOT overwrite completed status
        assert store2.fail_batch(ids=claimed_ids, worker_id=winner_id, error="stale fail") is False
        summary = store2.get_status_summary("dtfood")
        assert summary["counts"].get("completed") == 2
    finally:
        db2.close()


def test_bounded_concurrency_attachment_and_2000_char_split(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    chunks = split_messenger_text("A" * 2500 + "\n\n" + "B" * 2000, max_length=2000)
    assert len(chunks) >= 3
    assert all(len(c) <= 2000 for c in chunks)

    db = Database(str(tmp_path / "conc.db"))
    try:
        store = MessengerQueueStore(db, debounce_seconds=0.0, grace_period_seconds=0.0)
        for i in range(4):
            store.enqueue(
                team_id="dtfood",
                sender_id=f"sender_{i}",
                mid=f"att_{i}",
                meta_timestamp=100 + i,
                payload={"text": "", "has_attachment": True},
            )

        active_now = 0
        max_seen = 0
        counter_lock = threading.Lock()
        sent_texts: list[tuple[str, str]] = []

        class _FakeResp:
            status_code = 200
            text = "ok"

        def _slow_post(url: str, params=None, json=None, headers=None, timeout=15):
            nonlocal active_now, max_seen
            with counter_lock:
                active_now += 1
                max_seen = max(max_seen, active_now)
            time.sleep(0.08)
            if "message" in (json or {}):
                sent_texts.append((json["recipient"]["id"], json["message"]["text"]))
            with counter_lock:
                active_now -= 1
            return _FakeResp()

        monkeypatch.setattr("app.services.integrations.messenger.requests.post", _slow_post)

        settings = Settings(
            _env_file=None,
            app_env="test",
            page_access_token="tok",
            messenger_sync_drain_in_test=True,
        )

        class _NeverCalledChat:
            def get_conversation_lock(self, *a, **kw):
                raise AssertionError("ChatService should not be called for non-text attachment (0-token)")

        dispatcher = MessengerDispatcher(settings, _NeverCalledChat())  # type: ignore[arg-type]
        worker = MessengerQueueWorker(store, dispatcher, max_concurrency=2, poll_interval_seconds=0.02)
        worker.start()
        try:
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if store.get_status_summary("dtfood")["counts"].get("completed", 0) == 4:
                    break
                time.sleep(0.05)
        finally:
            worker.stop()

        assert store.get_status_summary("dtfood")["counts"].get("completed") == 4
        assert len(sent_texts) == 4
        assert max_seen <= 2
    finally:
        db.close()
