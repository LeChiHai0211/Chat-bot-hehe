"""SQLite-backed per-conversation order draft persistence."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from app.db import Database, utc_now_iso


class OrderDraftService:
    """Stores and updates in-progress order slots across conversation turns."""

    def __init__(self, db: Database, *, default_ttl_hours: float = 6.0) -> None:
        self.db = db
        self.default_ttl_hours = max(0.5, float(default_ttl_hours))

    def get_draft(
        self,
        team_id: str,
        user_id: str,
        conversation_id: str,
    ) -> dict[str, Any] | None:
        """Return active, non-expired open draft payload or None."""
        now = utc_now_iso()
        with self.db._lock:
            conn = self.db._connect()
            try:
                row = conn.execute(
                    """
                    SELECT * FROM order_drafts
                    WHERE team_id = ? AND user_id = ? AND conversation_id = ?
                      AND status = 'open' AND expires_at > ?
                    """,
                    (team_id, user_id, conversation_id, now),
                ).fetchone()
                if row is None:
                    return None
                try:
                    payload = json.loads(row["payload_json"])
                except json.JSONDecodeError:
                    payload = {}
                return {
                    "team_id": row["team_id"],
                    "user_id": row["user_id"],
                    "conversation_id": row["conversation_id"],
                    "payload": payload if isinstance(payload, dict) else {},
                    "status": row["status"],
                    "updated_at": row["updated_at"],
                    "expires_at": row["expires_at"],
                }
            finally:
                self.db._close_conn(conn)

    def upsert_draft(
        self,
        team_id: str,
        user_id: str,
        conversation_id: str,
        patch: dict[str, Any],
        *,
        ttl_hours: float | None = None,
    ) -> dict[str, Any]:
        """Merge non-empty fields into an open order draft."""
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        exp = (now_dt + timedelta(hours=ttl_hours or self.default_ttl_hours)).isoformat()

        with self.db._lock:
            conn = self.db._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                existing = conn.execute(
                    """
                    SELECT payload_json, status, expires_at FROM order_drafts
                    WHERE team_id = ? AND user_id = ? AND conversation_id = ?
                    """,
                    (team_id, user_id, conversation_id),
                ).fetchone()

                merged: dict[str, Any] = {}
                if existing is not None and existing["status"] == "open" and existing["expires_at"] > now:
                    try:
                        prev = json.loads(existing["payload_json"])
                        if isinstance(prev, dict):
                            merged.update(prev)
                    except json.JSONDecodeError:
                        pass

                for k, v in patch.items():
                    if v is not None and str(v).strip() != "":
                        merged[k] = v

                payload_json = json.dumps(merged, ensure_ascii=False)
                conn.execute(
                    """
                    INSERT INTO order_drafts (
                        team_id, user_id, conversation_id, payload_json, status, updated_at, expires_at
                    ) VALUES (?, ?, ?, ?, 'open', ?, ?)
                    ON CONFLICT(team_id, user_id, conversation_id) DO UPDATE SET
                        payload_json = excluded.payload_json,
                        status = 'open',
                        updated_at = excluded.updated_at,
                        expires_at = excluded.expires_at
                    """,
                    (team_id, user_id, conversation_id, payload_json, now, exp),
                )
                conn.commit()
                return {
                    "team_id": team_id,
                    "user_id": user_id,
                    "conversation_id": conversation_id,
                    "payload": merged,
                    "status": "open",
                    "updated_at": now,
                    "expires_at": exp,
                }
            except Exception:
                conn.rollback()
                raise
            finally:
                self.db._close_conn(conn)

    def close_draft(
        self,
        team_id: str,
        user_id: str,
        conversation_id: str,
        *,
        status: str = "cancelled",
    ) -> bool:
        """Close an open draft (e.g. 'committed' or 'cancelled')."""
        now = utc_now_iso()
        with self.db._lock:
            conn = self.db._connect()
            try:
                cur = conn.execute(
                    """
                    UPDATE order_drafts
                    SET status = ?, updated_at = ?
                    WHERE team_id = ? AND user_id = ? AND conversation_id = ? AND status = 'open'
                    """,
                    (status, now, team_id, user_id, conversation_id),
                )
                conn.commit()
                return cur.rowcount > 0
            finally:
                self.db._close_conn(conn)

    def cleanup_expired_drafts(self) -> int:
        """Delete expired order drafts."""
        now = utc_now_iso()
        with self.db._lock:
            conn = self.db._connect()
            try:
                cur = conn.execute(
                    "DELETE FROM order_drafts WHERE expires_at <= ?",
                    (now,),
                )
                conn.commit()
                return cur.rowcount
            finally:
                self.db._close_conn(conn)
