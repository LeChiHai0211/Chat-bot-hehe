"""Stage 5 HandoffService: structured 6-part human handoff persistence and status lifecycle."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re
import uuid
from typing import Any

from app.db import Database, utc_now_iso

VALID_HANDOFF_STATUSES = {"pending_agent", "accepted", "closed"}


def _mask_pii(text: str) -> str:
    return re.sub(r"(?<!\d)0\d{8,10}(?!\d)", "[SĐT]", text or "").strip()


def _safe_json_load(raw: Any) -> list[Any]:
    if not raw or not isinstance(raw, str):
        return []
    try:
        val = json.loads(raw)
        return val if isinstance(val, list) else []
    except json.JSONDecodeError:
        return []


class HandoffService:
    """Manages team-scoped human handoff requests with deduplication and 6-part summaries."""

    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def build_handoff_summary(
        *,
        team_id: str,
        user_id: str,
        conversation_id: str,
        customer_need: str,
        related_products: list[dict[str, Any]] | None = None,
        confirmed_info: list[str] | None = None,
        open_questions: list[str] | None = None,
        reason: str = "",
    ) -> str:
        """Build a structured 6-section summary for DT Food support staff without leaking PII."""
        prods = related_products or []
        prod_lines = (
            ", ".join(
                f"{p.get('name', 'Chưa rõ')} (SKU: {p.get('sku') or 'N/A'}, Quy cách: {p.get('spec_unit') or 'N/A'})"
                for p in prods
            )
            if prods
            else "Chưa xác định"
        )
        conf_str = "; ".join(_mask_pii(str(c)) for c in (confirmed_info or [])) or "Chưa có"
        open_str = "; ".join(_mask_pii(str(q)) for q in (open_questions or [])) or "Không"
        clean_need = _mask_pii(customer_need) or "Khách cần hỗ trợ"
        clean_reason = _mask_pii(reason) or "Chuyển nhân viên kiểm tra"

        return (
            "1. Thông tin khách hàng:\n"
            f"- Sender ID: {user_id}\n"
            f"- Conversation ID: {conversation_id}\n"
            f"- Team ID: {team_id}\n"
            "2. Nhu cầu khách hàng:\n"
            f"- {clean_need}\n"
            "3. Sản phẩm liên quan:\n"
            f"- {prod_lines}\n"
            "4. Thông tin đã xác nhận:\n"
            f"- {conf_str}\n"
            "5. Thông tin còn thiếu / cần kiểm tra:\n"
            f"- {open_str}\n"
            "6. Lý do chuyển nhân viên:\n"
            f"- {clean_reason}"
        )

    @staticmethod
    def _row_to_dict(row: Any) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "team_id": str(row["team_id"]),
            "user_id": str(row["user_id"]),
            "conversation_id": str(row["conversation_id"]),
            "idempotency_key": str(row["idempotency_key"]),
            "customer_need": str(row["customer_need"]),
            "related_products": _safe_json_load(row["related_products_json"]),
            "summary": str(row["summary"]),
            "confirmed_info": _safe_json_load(row["confirmed_info_json"]),
            "open_questions": _safe_json_load(row["open_questions_json"]),
            "reason": str(row["reason"]),
            "status": str(row["status"]),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }

    @staticmethod
    def _build_idempotency_key(
        team_id: str,
        explicit_key: str | None = None,
    ) -> str:
        if explicit_key and explicit_key.strip():
            digest = hashlib.sha256(explicit_key.strip().encode("utf-8")).hexdigest()[:24]
            return f"ho:{team_id.strip()}:evt:{digest}"
        return f"ho:{team_id.strip()}:req:{uuid.uuid4().hex}"

    def create_handoff(
        self,
        *,
        team_id: str,
        user_id: str,
        conversation_id: str,
        customer_need: str,
        reason: str,
        related_products: list[dict[str, Any]] | None = None,
        confirmed_info: list[str] | None = None,
        open_questions: list[str] | None = None,
        idempotency_key: str | None = None,
        event_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """Create a deduplicated pending_agent handoff request with per-mid batch idempotency."""
        clean_need = _mask_pii(customer_need) or "Cần nhân viên hỗ trợ"
        clean_reason = _mask_pii(reason) or "Chuyển nhân viên"
        prods = list(related_products or [])
        conf = [_mask_pii(str(x)) for x in (confirmed_info or []) if str(x).strip()]
        opens = [_mask_pii(str(x)) for x in (open_questions or []) if str(x).strip()]

        clean_event_ids = [str(eid).strip() for eid in (event_ids or []) if str(eid).strip()]
        if not clean_event_ids and idempotency_key and idempotency_key.strip():
            clean_event_ids = [idempotency_key.strip()]

        summary = self.build_handoff_summary(
            team_id=team_id,
            user_id=user_id,
            conversation_id=conversation_id,
            customer_need=clean_need,
            related_products=prods,
            confirmed_info=conf,
            open_questions=opens,
            reason=clean_reason,
        )
        now = utc_now_iso()

        with self.db._lock:
            conn = self.db._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")

                unseen_event_ids: list[str] = []
                first_existing_handoff_id: str | None = None

                for eid in clean_event_ids:
                    mid_key = f"ho_mid:{team_id.strip()}:{eid}"
                    seen_row = conn.execute(
                        "SELECT result_json FROM tool_executions WHERE idempotency_key = ? AND status = 'completed'",
                        (mid_key,),
                    ).fetchone()
                    if seen_row is not None and seen_row["result_json"]:
                        if first_existing_handoff_id is None:
                            first_existing_handoff_id = str(seen_row["result_json"])
                    else:
                        unseen_event_ids.append(eid)

                # If all event_ids in this batch were already processed -> return existing handoff (no duplicate!)
                if clean_event_ids and not unseen_event_ids and first_existing_handoff_id:
                    existing = conn.execute(
                        "SELECT * FROM handoff_requests WHERE team_id = ? AND id = ?",
                        (team_id, first_existing_handoff_id),
                    ).fetchone()
                    if existing is not None:
                        conn.commit()
                        out = self._row_to_dict(existing)
                        out["duplicate"] = True
                        return out

                idem_source = "|".join(unseen_event_ids) if unseen_event_ids else idempotency_key
                idem = self._build_idempotency_key(team_id, idem_source)

                if idem_source and idem_source.strip():
                    existing = conn.execute(
                        """
                        SELECT * FROM handoff_requests
                        WHERE team_id = ? AND idempotency_key = ?
                        LIMIT 1
                        """,
                        (team_id, idem),
                    ).fetchone()
                    if existing is not None:
                        conn.commit()
                        out = self._row_to_dict(existing)
                        out["duplicate"] = True
                        return out

                date_part = datetime.now(timezone.utc).strftime("%Y%m%d")
                handoff_id = f"HO-{date_part}-{uuid.uuid4().hex[:8].upper()}"
                conn.execute(
                    """
                    INSERT INTO handoff_requests (
                        id, team_id, user_id, conversation_id, idempotency_key,
                        customer_need, related_products_json, summary,
                        confirmed_info_json, open_questions_json, reason,
                        status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending_agent', ?, ?)
                    """,
                    (
                        handoff_id,
                        team_id,
                        user_id,
                        conversation_id,
                        idem,
                        clean_need,
                        json.dumps(prods, ensure_ascii=False),
                        summary,
                        json.dumps(conf, ensure_ascii=False),
                        json.dumps(opens, ensure_ascii=False),
                        clean_reason,
                        now,
                        now,
                    ),
                )

                for eid in unseen_event_ids:
                    mid_key = f"ho_mid:{team_id.strip()}:{eid}"
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO tool_executions (
                            idempotency_key, team_id, conversation_id, tool_name,
                            status, result_json, error_text, created_at, updated_at
                        ) VALUES (?, ?, ?, 'handoff_mid', 'completed', ?, NULL, ?, ?)
                        """,
                        (mid_key, team_id, conversation_id, handoff_id, now, now),
                    )

                row = conn.execute(
                    "SELECT * FROM handoff_requests WHERE id = ? AND team_id = ?",
                    (handoff_id, team_id),
                ).fetchone()
                conn.commit()
                out = self._row_to_dict(row)
                out["duplicate"] = False
                return out
            except Exception:
                conn.rollback()
                raise
            finally:
                self.db._close_conn(conn)

    def get_handoff(self, team_id: str, handoff_id: str) -> dict[str, Any] | None:
        with self.db._lock:
            conn = self.db._connect()
            try:
                row = conn.execute(
                    "SELECT * FROM handoff_requests WHERE team_id = ? AND id = ?",
                    (team_id, handoff_id),
                ).fetchone()
                return self._row_to_dict(row) if row is not None else None
            finally:
                self.db._close_conn(conn)

    def get_pending_handoffs(self, team_id: str, *, limit: int = 50) -> list[dict[str, Any]]:
        with self.db._lock:
            conn = self.db._connect()
            try:
                rows = conn.execute(
                    """
                    SELECT * FROM handoff_requests
                    WHERE team_id = ? AND status = 'pending_agent'
                    ORDER BY created_at ASC
                    LIMIT ?
                    """,
                    (team_id, limit),
                ).fetchall()
                return [self._row_to_dict(r) for r in rows]
            finally:
                self.db._close_conn(conn)

    def get_customer_handoffs(
        self,
        team_id: str,
        user_id: str,
        *,
        conversation_id: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["team_id = ?", "user_id = ?"]
        params: list[Any] = [team_id, user_id]
        if conversation_id is not None:
            clauses.append("conversation_id = ?")
            params.append(conversation_id)
        with self.db._lock:
            conn = self.db._connect()
            try:
                rows = conn.execute(
                    f"SELECT * FROM handoff_requests WHERE {' AND '.join(clauses)} ORDER BY created_at DESC",
                    params,
                ).fetchall()
                return [self._row_to_dict(r) for r in rows]
            finally:
                self.db._close_conn(conn)

    def update_handoff_status(
        self,
        team_id: str,
        handoff_id: str,
        *,
        new_status: str,
    ) -> dict[str, Any] | None:
        if new_status not in VALID_HANDOFF_STATUSES:
            raise ValueError(f"Invalid handoff status: {new_status!r}")
        now = utc_now_iso()
        with self.db._lock:
            conn = self.db._connect()
            try:
                cur = conn.execute(
                    """
                    UPDATE handoff_requests
                    SET status = ?, updated_at = ?
                    WHERE team_id = ? AND id = ?
                    """,
                    (new_status, now, team_id, handoff_id),
                )
                conn.commit()
                if cur.rowcount != 1:
                    return None
                row = conn.execute(
                    "SELECT * FROM handoff_requests WHERE team_id = ? AND id = ?",
                    (team_id, handoff_id),
                ).fetchone()
                return self._row_to_dict(row) if row is not None else None
            finally:
                self.db._close_conn(conn)
