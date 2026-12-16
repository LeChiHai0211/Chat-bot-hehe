"""Transactional Order Outbox worker with atomic claim, lease recovery, retry, and replay."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
import threading
import uuid
from typing import Any

from app.db import Database, utc_now_iso
from app.services.providers.order_sink import OrderSink

logger = logging.getLogger(__name__)


class OrderOutboxWorker:
    """Processes order_outbox events asynchronously with lease-based concurrency safety."""

    def __init__(
        self,
        db: Database,
        sinks: dict[str, OrderSink],
        *,
        worker_id: str | None = None,
        lease_seconds: float = 30.0,
        poll_interval_seconds: float = 1.0,
        base_backoff_seconds: float = 2.0,
    ) -> None:
        self.db = db
        self.sinks = dict(sinks)
        self.worker_id = worker_id or f"outbox-{uuid.uuid4().hex[:8]}"
        self.lease_seconds = max(0.05, float(lease_seconds))
        self.poll_interval_seconds = max(0.1, float(poll_interval_seconds))
        self.base_backoff_seconds = max(0.2, float(base_backoff_seconds))
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._process_lock = threading.Lock()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name=f"OrderOutboxWorker-{self.worker_id}",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout_seconds: float = 5.0) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout_seconds)
        self._thread = None

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                processed = self.process_once(limit=10)
                if processed > 0:
                    continue
            except Exception:
                logger.exception("OrderOutboxWorker loop error")
            self._stop_event.wait(self.poll_interval_seconds)

    def recover_expired_leases(self) -> int:
        """Reclaim processing rows whose lease expired after a worker crash."""
        now = utc_now_iso()
        with self.db._lock:
            conn = self.db._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                cur_dl = conn.execute(
                    """
                    UPDATE order_outbox
                    SET status = 'dead_letter',
                        lease_owner = NULL,
                        lease_expires_at = NULL,
                        last_error = COALESCE(last_error, 'Lease expired at max attempts'),
                        updated_at = ?
                    WHERE status = 'processing'
                      AND lease_expires_at IS NOT NULL
                      AND lease_expires_at <= ?
                      AND attempt_count >= max_attempts
                    """,
                    (now, now),
                )
                cur_retry = conn.execute(
                    """
                    UPDATE order_outbox
                    SET status = 'retry',
                        lease_owner = NULL,
                        lease_expires_at = NULL,
                        next_retry_at = ?,
                        last_error = COALESCE(last_error, 'Lease expired; recovered for retry'),
                        updated_at = ?
                    WHERE status = 'processing'
                      AND lease_expires_at IS NOT NULL
                      AND lease_expires_at <= ?
                      AND attempt_count < max_attempts
                    """,
                    (now, now, now),
                )
                conn.commit()
                return int(cur_dl.rowcount) + int(cur_retry.rowcount)
            except Exception:
                conn.rollback()
                raise
            finally:
                self.db._close_conn(conn)

    def claim_next(self) -> dict[str, Any] | None:
        """Atomically claim one due outbox row for this worker."""
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        lease_exp = (now_dt + timedelta(seconds=self.lease_seconds)).isoformat()

        with self.db._lock:
            conn = self.db._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                candidate = conn.execute(
                    """
                    SELECT id FROM order_outbox
                    WHERE status IN ('pending', 'retry')
                      AND (next_retry_at IS NULL OR next_retry_at <= ?)
                    ORDER BY id ASC
                    LIMIT 1
                    """,
                    (now,),
                ).fetchone()
                if candidate is None:
                    conn.commit()
                    return None

                row_id = int(candidate["id"])
                cur = conn.execute(
                    """
                    UPDATE order_outbox
                    SET status = 'processing',
                        lease_owner = ?,
                        lease_expires_at = ?,
                        attempt_count = attempt_count + 1,
                        updated_at = ?
                    WHERE id = ?
                      AND status IN ('pending', 'retry')
                    """,
                    (self.worker_id, lease_exp, now, row_id),
                )
                if cur.rowcount != 1:
                    conn.commit()
                    return None

                claimed = conn.execute(
                    "SELECT * FROM order_outbox WHERE id = ?",
                    (row_id,),
                ).fetchone()
                conn.commit()
                return dict(claimed) if claimed is not None else None
            except Exception:
                conn.rollback()
                raise
            finally:
                self.db._close_conn(conn)

    def _update_order_sync_status(self, conn: Any, order_id: str, now: str) -> None:
        rows = conn.execute(
            "SELECT status FROM order_outbox WHERE order_id = ?",
            (order_id,),
        ).fetchall()
        if not rows:
            return
        statuses = {str(r["status"]) for r in rows}
        if statuses == {"delivered"}:
            sync_status = "synced"
        elif statuses == {"dead_letter"}:
            sync_status = "failed"
        elif "delivered" in statuses or "dead_letter" in statuses:
            sync_status = "partial"
        else:
            sync_status = "pending"

        conn.execute(
            "UPDATE orders SET sync_status = ?, updated_at = ? WHERE order_id = ?",
            (sync_status, now, order_id),
        )

    def _finalize_claimed(
        self,
        *,
        outbox_id: int,
        order_id: str,
        new_status: str,
        last_error: str | None = None,
        next_retry_at: str | None = None,
    ) -> bool:
        """Finalize state ONLY if this worker still owns the lease."""
        now = utc_now_iso()
        delivered_at = now if new_status == "delivered" else None
        with self.db._lock:
            conn = self.db._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.execute(
                    """
                    UPDATE order_outbox
                    SET status = ?,
                        lease_owner = NULL,
                        lease_expires_at = NULL,
                        next_retry_at = ?,
                        last_error = ?,
                        delivered_at = COALESCE(?, delivered_at),
                        updated_at = ?
                    WHERE id = ?
                      AND status = 'processing'
                      AND lease_owner = ?
                    """,
                    (
                        new_status,
                        next_retry_at,
                        last_error,
                        delivered_at,
                        now,
                        outbox_id,
                        self.worker_id,
                    ),
                )
                if cur.rowcount != 1:
                    conn.commit()
                    return False
                self._update_order_sync_status(conn, order_id, now)
                conn.commit()
                return True
            except Exception:
                conn.rollback()
                raise
            finally:
                self.db._close_conn(conn)

    def process_once(self, *, limit: int = 10) -> int:
        """Recover expired leases and process up to ``limit`` due outbox items."""
        with self._process_lock:
            return self._process_once_unlocked(limit=limit)

    def _process_once_unlocked(self, *, limit: int = 10) -> int:
        """Execute one pass of outbox processing (caller holds _process_lock)."""
        self.recover_expired_leases()
        processed = 0
        for _ in range(limit):
            row = self.claim_next()
            if row is None:
                break
            processed += 1

            outbox_id = int(row["id"])
            order_id = str(row["order_id"])
            dest = str(row["destination"])
            idem_key = str(row["idempotency_key"])
            attempts = int(row["attempt_count"])
            max_attempts = int(row["max_attempts"])

            sink = self.sinks.get(dest)
            if sink is None:
                self._finalize_claimed(
                    outbox_id=outbox_id,
                    order_id=order_id,
                    new_status="dead_letter",
                    last_error=f"No OrderSink registered for destination={dest}",
                )
                continue

            try:
                payload = json.loads(row["payload_json"])
            except json.JSONDecodeError as exc:
                self._finalize_claimed(
                    outbox_id=outbox_id,
                    order_id=order_id,
                    new_status="dead_letter",
                    last_error=f"Invalid payload JSON: {exc}",
                )
                continue

            try:
                result = sink.send_order(payload, idempotency_key=idem_key)
            except Exception as exc:
                from app.services.integrations.google_sheet import _is_retryable_sink_error
                from app.services.providers.order_sink import OrderDeliveryResult

                result = OrderDeliveryResult(
                    success=False,
                    retryable=_is_retryable_sink_error(exc),
                    error=str(exc),
                )
            if result.success:
                self._finalize_claimed(
                    outbox_id=outbox_id,
                    order_id=order_id,
                    new_status="delivered",
                    last_error=None,
                )
            elif not result.retryable or attempts >= max_attempts:
                self._finalize_claimed(
                    outbox_id=outbox_id,
                    order_id=order_id,
                    new_status="dead_letter",
                    last_error=result.error or "Delivery failed permanently",
                )
            else:
                backoff = self.base_backoff_seconds * (2 ** max(0, attempts - 1))
                next_retry = (
                    datetime.now(timezone.utc) + timedelta(seconds=backoff)
                ).isoformat()
                self._finalize_claimed(
                    outbox_id=outbox_id,
                    order_id=order_id,
                    new_status="retry",
                    last_error=result.error or "Transient delivery error",
                    next_retry_at=next_retry,
                )

        return processed

    def replay_dead_letter(self, team_id: str, outbox_id: int) -> bool:
        """Reset a dead_letter outbox event back to pending for controlled replay."""
        now = utc_now_iso()
        with self.db._lock:
            conn = self.db._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.execute(
                    """
                    UPDATE order_outbox
                    SET status = 'pending',
                        attempt_count = 0,
                        next_retry_at = ?,
                        lease_owner = NULL,
                        lease_expires_at = NULL,
                        last_error = NULL,
                        updated_at = ?
                    WHERE id = ? AND team_id = ? AND status = 'dead_letter'
                    """,
                    (now, now, outbox_id, team_id),
                )
                if cur.rowcount == 1:
                    row = conn.execute(
                        "SELECT order_id FROM order_outbox WHERE id = ?",
                        (outbox_id,),
                    ).fetchone()
                    if row is not None:
                        self._update_order_sync_status(conn, str(row["order_id"]), now)
                conn.commit()
                return cur.rowcount == 1
            except Exception:
                conn.rollback()
                raise
            finally:
                self.db._close_conn(conn)
