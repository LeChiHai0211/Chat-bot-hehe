"""SQLite persistent Messenger queue with deduplication, watermark/debounce, and atomic lease claim."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
from typing import Any

from app.db import Database, utc_now_iso

logger = logging.getLogger(__name__)


class MessengerQueueStore:
    """Persistent FIFO/debounce queue per (team_id, sender_id) backed by SQLite."""

    def __init__(
        self,
        db: Database,
        *,
        debounce_seconds: float = 3.0,
        grace_period_seconds: float = 1.5,
        max_wait_seconds: float = 8.0,
        lease_seconds: float = 45.0,
        base_backoff_seconds: float = 2.0,
    ) -> None:
        self.db = db
        self.debounce_seconds = max(0.0, float(debounce_seconds))
        self.grace_period_seconds = max(0.0, float(grace_period_seconds))
        self.max_wait_seconds = max(0.0, float(max_wait_seconds))
        self.lease_seconds = max(0.05, float(lease_seconds))
        self.base_backoff_seconds = max(0.1, float(base_backoff_seconds))

    def enqueue(
        self,
        *,
        team_id: str,
        sender_id: str,
        mid: str,
        meta_timestamp: int,
        payload: dict[str, Any],
        received_at: str | None = None,
    ) -> tuple[bool, bool]:
        """Persist a webhook event into messenger_queue.

        Returns ``(inserted, is_late_arrival)``. Duplicate ``(team_id, mid)`` returns ``(False, False)``.
        """
        now = received_at or utc_now_iso()
        payload_json = json.dumps(payload, ensure_ascii=False)

        with self.db._lock:
            conn = self.db._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                wm_row = conn.execute(
                    """
                    SELECT MAX(meta_timestamp) AS max_ts
                    FROM messenger_queue
                    WHERE team_id = ? AND sender_id = ?
                      AND status IN ('processing', 'completed')
                    """,
                    (team_id, sender_id),
                ).fetchone()
                max_ts = wm_row["max_ts"] if wm_row is not None else None
                is_late = 1 if (max_ts is not None and int(meta_timestamp) < int(max_ts)) else 0

                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO messenger_queue (
                        team_id, sender_id, mid, meta_timestamp, received_at,
                        payload_json, status, is_late_arrival, attempt_count,
                        max_attempts, next_retry_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, 0, 3, ?, ?)
                    """,
                    (
                        team_id,
                        sender_id,
                        mid,
                        int(meta_timestamp),
                        now,
                        payload_json,
                        is_late,
                        now,
                        now,
                    ),
                )
                conn.commit()
                inserted = cur.rowcount == 1
                if inserted and is_late:
                    logger.warning(
                        "Late-arrival Messenger webhook for team=%s sender=%s mid=%s (meta_ts=%s < watermark=%s)",
                        team_id,
                        sender_id,
                        mid,
                        meta_timestamp,
                        max_ts,
                    )
                return inserted, bool(is_late)
            except Exception:
                conn.rollback()
                raise
            finally:
                self.db._close_conn(conn)

    def recover_expired_leases(self) -> int:
        """Reclaim processing rows whose lease expired after a worker crash."""
        now = utc_now_iso()
        with self.db._lock:
            conn = self.db._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                cur_dl = conn.execute(
                    """
                    UPDATE messenger_queue
                    SET status = 'dead_letter',
                        lease_owner = NULL,
                        lease_expires_at = NULL,
                        last_error = COALESCE(last_error, 'Lease expired at max attempts')
                    WHERE status = 'processing'
                      AND lease_expires_at IS NOT NULL
                      AND lease_expires_at <= ?
                      AND attempt_count >= max_attempts
                    """,
                    (now,),
                )
                cur_retry = conn.execute(
                    """
                    UPDATE messenger_queue
                    SET status = 'retry',
                        lease_owner = NULL,
                        lease_expires_at = NULL,
                        next_retry_at = ?,
                        last_error = COALESCE(last_error, 'Lease expired; recovered for retry')
                    WHERE status = 'processing'
                      AND lease_expires_at IS NOT NULL
                      AND lease_expires_at <= ?
                      AND attempt_count < max_attempts
                    """,
                    (now, now),
                )
                conn.commit()
                return int(cur_dl.rowcount) + int(cur_retry.rowcount)
            except Exception:
                conn.rollback()
                raise
            finally:
                self.db._close_conn(conn)

    def _is_batch_ready(self, rows: list[Any], now_dt: datetime, ignore_debounce: bool) -> bool:
        if ignore_debounce:
            return True
        # Retries or late arrivals should not wait for a new debounce window.
        if any(str(r["status"]) == "retry" or int(r["is_late_arrival"]) == 1 for r in rows):
            return True

        quiet_window = max(self.debounce_seconds, self.grace_period_seconds)
        if quiet_window <= 0:
            return True

        received_times: list[datetime] = []
        for r in rows:
            try:
                dt = datetime.fromisoformat(str(r["received_at"]))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                received_times.append(dt)
            except ValueError:
                received_times.append(now_dt)

        first_dt = min(received_times)
        latest_dt = max(received_times)
        quiet_elapsed = (now_dt - latest_dt).total_seconds()
        total_elapsed = (now_dt - first_dt).total_seconds()
        return quiet_elapsed >= quiet_window or (self.max_wait_seconds > 0 and total_elapsed >= self.max_wait_seconds)

    def claim_next_sender_batch(
        self,
        *,
        worker_id: str,
        ignore_debounce: bool = False,
        now_dt: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Atomically claim one ready sender batch ordered by (meta_timestamp ASC, id ASC).

        Enforces per-sender single-flight: never claims a sender that already has a
        ``processing`` row.
        """
        current_dt = now_dt or datetime.now(timezone.utc)
        now = current_dt.isoformat()
        lease_exp = (current_dt + timedelta(seconds=self.lease_seconds)).isoformat()

        with self.db._lock:
            conn = self.db._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                sender_candidates = conn.execute(
                    """
                    SELECT q.team_id, q.sender_id
                    FROM messenger_queue q
                    WHERE q.status IN ('pending', 'retry')
                      AND (q.next_retry_at IS NULL OR q.next_retry_at <= ?)
                      AND NOT EXISTS (
                          SELECT 1 FROM messenger_queue p
                          WHERE p.team_id = q.team_id
                            AND p.sender_id = q.sender_id
                            AND p.status = 'processing'
                      )
                    GROUP BY q.team_id, q.sender_id
                    ORDER BY MIN(q.meta_timestamp) ASC, MIN(q.id) ASC
                    """,
                    (now,),
                ).fetchall()

                for cand in sender_candidates:
                    t_id = str(cand["team_id"])
                    s_id = str(cand["sender_id"])
                    rows = conn.execute(
                        """
                        SELECT * FROM messenger_queue
                        WHERE team_id = ? AND sender_id = ?
                          AND status IN ('pending', 'retry')
                          AND (next_retry_at IS NULL OR next_retry_at <= ?)
                        ORDER BY meta_timestamp ASC, id ASC
                        """,
                        (t_id, s_id, now),
                    ).fetchall()
                    if not rows:
                        continue
                    if not self._is_batch_ready(rows, current_dt, ignore_debounce):
                        continue

                    row_ids = [int(r["id"]) for r in rows]
                    placeholders = ",".join("?" for _ in row_ids)
                    cur = conn.execute(
                        f"""
                        UPDATE messenger_queue
                        SET status = 'processing',
                            lease_owner = ?,
                            lease_expires_at = ?,
                            attempt_count = attempt_count + 1
                        WHERE id IN ({placeholders})
                          AND status IN ('pending', 'retry')
                        """,
                        [worker_id, lease_exp, *row_ids],
                    )
                    if cur.rowcount != len(row_ids):
                        conn.rollback()
                        return []

                    claimed = conn.execute(
                        f"SELECT * FROM messenger_queue WHERE id IN ({placeholders}) ORDER BY meta_timestamp ASC, id ASC",
                        row_ids,
                    ).fetchall()
                    conn.commit()
                    return [dict(r) for r in claimed]

                conn.commit()
                return []
            except Exception:
                conn.rollback()
                raise
            finally:
                self.db._close_conn(conn)

    def complete_batch(self, *, ids: list[int], worker_id: str) -> bool:
        """Mark claimed batch rows completed only if still owned by ``worker_id``."""
        if not ids:
            return True
        now = utc_now_iso()
        placeholders = ",".join("?" for _ in ids)
        with self.db._lock:
            conn = self.db._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.execute(
                    f"""
                    UPDATE messenger_queue
                    SET status = 'completed',
                        lease_owner = NULL,
                        lease_expires_at = NULL,
                        processed_at = ?,
                        last_error = NULL
                    WHERE id IN ({placeholders})
                      AND status = 'processing'
                      AND lease_owner = ?
                    """,
                    [now, *ids, worker_id],
                )
                conn.commit()
                return cur.rowcount == len(ids)
            except Exception:
                conn.rollback()
                raise
            finally:
                self.db._close_conn(conn)

    def fail_batch(self, *, ids: list[int], worker_id: str, error: str) -> bool:
        """Transition claimed rows to retry or dead_letter only if still owned by ``worker_id``."""
        if not ids:
            return True
        now_dt = datetime.now(timezone.utc)
        placeholders = ",".join("?" for _ in ids)
        with self.db._lock:
            conn = self.db._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                rows = conn.execute(
                    f"""
                    SELECT id, attempt_count, max_attempts
                    FROM messenger_queue
                    WHERE id IN ({placeholders})
                      AND status = 'processing'
                      AND lease_owner = ?
                    """,
                    [*ids, worker_id],
                ).fetchall()
                if not rows:
                    conn.commit()
                    return False

                updated = 0
                for r in rows:
                    attempts = int(r["attempt_count"])
                    max_attempts = int(r["max_attempts"])
                    if attempts >= max_attempts:
                        cur = conn.execute(
                            """
                            UPDATE messenger_queue
                            SET status = 'dead_letter',
                                lease_owner = NULL,
                                lease_expires_at = NULL,
                                last_error = ?
                            WHERE id = ? AND status = 'processing' AND lease_owner = ?
                            """,
                            (error, int(r["id"]), worker_id),
                        )
                    else:
                        backoff = self.base_backoff_seconds * (2 ** max(0, attempts - 1))
                        next_retry = (now_dt + timedelta(seconds=backoff)).isoformat()
                        cur = conn.execute(
                            """
                            UPDATE messenger_queue
                            SET status = 'retry',
                                lease_owner = NULL,
                                lease_expires_at = NULL,
                                next_retry_at = ?,
                                last_error = ?
                            WHERE id = ? AND status = 'processing' AND lease_owner = ?
                            """,
                            (next_retry, error, int(r["id"]), worker_id),
                        )
                    updated += int(cur.rowcount)
                conn.commit()
                return updated == len(rows)
            except Exception:
                conn.rollback()
                raise
            finally:
                self.db._close_conn(conn)

    def get_status_summary(self, team_id: str | None = None) -> dict[str, Any]:
        """Return queue counts by status and oldest pending age."""
        clauses = ["1=1"]
        params: list[Any] = []
        if team_id is not None:
            clauses.append("team_id = ?")
            params.append(team_id)
        where_sql = " AND ".join(clauses)

        with self.db._lock:
            conn = self.db._connect()
            try:
                rows = conn.execute(
                    f"SELECT status, COUNT(*) AS cnt FROM messenger_queue WHERE {where_sql} GROUP BY status",
                    params,
                ).fetchall()
                counts = {str(r["status"]): int(r["cnt"]) for r in rows}
                oldest_row = conn.execute(
                    f"SELECT MIN(received_at) AS oldest FROM messenger_queue WHERE {where_sql} AND status IN ('pending', 'retry')",
                    params,
                ).fetchone()
                oldest_lag_seconds: float | None = None
                if oldest_row and oldest_row["oldest"]:
                    try:
                        oldest_dt = datetime.fromisoformat(str(oldest_row["oldest"]))
                        if oldest_dt.tzinfo is None:
                            oldest_dt = oldest_dt.replace(tzinfo=timezone.utc)
                        oldest_lag_seconds = max(
                            0.0, round((datetime.now(timezone.utc) - oldest_dt).total_seconds(), 2)
                        )
                    except ValueError:
                        pass
                return {
                    "counts": counts,
                    "oldest_pending_age_seconds": oldest_lag_seconds,
                }
            finally:
                self.db._close_conn(conn)
