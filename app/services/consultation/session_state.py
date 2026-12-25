"""Stage 2 lightweight SQLite SessionState manager (TTL 45 minutes)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
from typing import Any

from app.db import Database, utc_now_iso


def _safe_json_list(raw: Any) -> list[Any]:
    if not raw or not isinstance(raw, str):
        return []
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except json.JSONDecodeError:
        return []


@dataclass
class SessionState:
    team_id: str
    session_id: str
    turn_count: int = 0
    active_skus: list[str] = field(default_factory=list)
    recent_skus: list[str] = field(default_factory=list)
    customer_segment: str = "unknown"  # 'retail' | 'wholesale' | 'unknown'
    quoted_facts_cache: list[dict[str, Any]] = field(default_factory=list)
    last_disclaimers_sent: list[str] = field(default_factory=list)
    consultation_needs: dict[str, Any] = field(default_factory=dict)
    updated_at: str = ""
    expires_at: str = ""

    def format_prompt_block(self, max_chars: int = 360) -> str:
        """Render a compact SessionState summary for the prompt."""
        parts: list[str] = [f"Lượt={self.turn_count}", f"Khách={self.customer_segment}"]
        if self.active_skus:
            parts.append("SKU_đang_xét=" + ",".join(self.active_skus[:3]))
        elif self.recent_skus:
            parts.append("SKU_gần_đây=" + ",".join(self.recent_skus[:2]))
        if self.consultation_needs:
            need_bits: list[str] = []
            if self.consultation_needs.get("recipient"):
                need_bits.append(f"đối_tượng={self.consultation_needs['recipient']}")
            elif self.consultation_needs.get("audience_tags"):
                need_bits.append("đối_tượng=" + ",".join(str(x) for x in self.consultation_needs["audience_tags"][:2]))
            if self.consultation_needs.get("occasion"):
                need_bits.append(f"dịp={self.consultation_needs['occasion']}")
            bmin = self.consultation_needs.get("budget_min")
            bmax = self.consultation_needs.get("budget_max")
            if bmin or bmax:
                need_bits.append(f"ngân_sách={bmin or 0}-{bmax or '∞'}")
            sp = self.consultation_needs.get("sugar_preference")
            if sp and sp != "any":
                need_bits.append(f"đường={sp}")
            hc = self.consultation_needs.get("health_constraints") or []
            if hc:
                need_bits.append("lưu_ý=" + ",".join(str(x) for x in hc[:2]))
            if need_bits:
                parts.append("Nhu_cầu=(" + "; ".join(need_bits) + ")")
        if self.quoted_facts_cache:
            last_q = str(self.quoted_facts_cache[-1].get("summary", "")).strip()
            if last_q:
                parts.append(f"Đã_báo={last_q[:90]}")
        text = "# TRẠNG THÁI PHIÊN: " + " | ".join(parts)
        return text[:max_chars]


def _safe_json_dict(raw: Any) -> dict[str, Any]:
    if not raw or not isinstance(raw, str):
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def merge_consultation_needs(
    prev: dict[str, Any] | None,
    patch: dict[str, Any] | None,
) -> dict[str, Any]:
    """Incrementally merge consultation needs without dropping prior constraints."""
    merged: dict[str, Any] = dict(prev or {})
    if not patch or not isinstance(patch, dict):
        return merged

    for list_key in ("audience_tags", "health_constraints"):
        existing_vals = [str(x) for x in (merged.get(list_key) or []) if str(x).strip()]
        new_vals = [str(x) for x in (patch.get(list_key) or []) if str(x).strip()]
        if new_vals:
            deduped: list[str] = []
            for v in [*existing_vals, *new_vals]:
                if v not in deduped:
                    deduped.append(v)
            merged[list_key] = deduped

    for scalar_key in ("recipient", "occasion", "package_preference", "rejected_hint"):
        val = patch.get(scalar_key)
        if val is not None and str(val).strip():
            merged[scalar_key] = str(val).strip()

    sp = patch.get("sugar_preference")
    if sp is not None and str(sp).strip():
        sp_s = str(sp).strip()
        # Never downgrade a stricter sugar constraint unless explicitly reset
        if sp_s != "any" or not merged.get("sugar_preference"):
            merged["sugar_preference"] = sp_s

    for num_key in ("budget_min", "budget_max"):
        if num_key in patch and patch[num_key] is not None:
            try:
                merged[num_key] = int(patch[num_key])
            except (TypeError, ValueError):
                pass

    return merged


class SessionStateManager:
    """Persists lightweight SessionState isolated by (team_id, session_id) with 45-min TTL."""

    def __init__(self, db: Database, *, ttl_minutes: float = 45.0) -> None:
        self.db = db
        self.ttl_minutes = max(1.0, float(ttl_minutes))
        self._schema_ready = False

    def _ensure_columns(self, conn: Any) -> None:
        if self._schema_ready:
            return
        cols = {
            str(r["name"])
            for r in conn.execute("PRAGMA table_info(session_states)").fetchall()
        }
        if "consultation_needs_json" not in cols:
            conn.execute(
                "ALTER TABLE session_states ADD COLUMN consultation_needs_json TEXT NOT NULL DEFAULT '{}'"
            )
            conn.commit()
        self._schema_ready = True

    @staticmethod
    def make_session_id(user_id: str, conversation_id: str) -> str:
        return f"{user_id.strip() or 'anonymous'}:{conversation_id.strip() or 'default'}"

    def get_state(self, team_id: str, session_id: str) -> SessionState | None:
        now = utc_now_iso()
        with self.db._lock:
            conn = self.db._connect()
            try:
                self._ensure_columns(conn)
                row = conn.execute(
                    """
                    SELECT * FROM session_states
                    WHERE team_id = ? AND session_id = ? AND expires_at > ?
                    """,
                    (team_id, session_id, now),
                ).fetchone()
                if row is None:
                    return None
                keys = set(row.keys())
                return SessionState(
                    team_id=str(row["team_id"]),
                    session_id=str(row["session_id"]),
                    turn_count=int(row["turn_count"] or 0),
                    active_skus=[str(x) for x in _safe_json_list(row["active_skus_json"]) if x],
                    recent_skus=[str(x) for x in _safe_json_list(row["recent_skus_json"]) if x],
                    customer_segment=str(row["customer_segment"] or "unknown"),
                    quoted_facts_cache=[
                        dict(x) for x in _safe_json_list(row["quoted_facts_json"]) if isinstance(x, dict)
                    ],
                    last_disclaimers_sent=[
                        str(x) for x in _safe_json_list(row["last_disclaimers_json"]) if x
                    ],
                    consultation_needs=(
                        _safe_json_dict(row["consultation_needs_json"])
                        if "consultation_needs_json" in keys
                        else {}
                    ),
                    updated_at=str(row["updated_at"]),
                    expires_at=str(row["expires_at"]),
                )
            finally:
                self.db._close_conn(conn)

    def update_state(
        self,
        team_id: str,
        session_id: str,
        *,
        active_skus: list[str] | None = None,
        clear_active_skus: bool = False,
        customer_segment: str | None = None,
        quoted_fact: dict[str, Any] | None = None,
        disclaimers_sent: list[str] | None = None,
        consultation_needs: dict[str, Any] | None = None,
        reset_consultation_needs: bool = False,
        ttl_minutes: float | None = None,
    ) -> SessionState:
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        exp = (now_dt + timedelta(minutes=ttl_minutes or self.ttl_minutes)).isoformat()

        with self.db._lock:
            conn = self.db._connect()
            try:
                self._ensure_columns(conn)
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT * FROM session_states WHERE team_id = ? AND session_id = ?",
                    (team_id, session_id),
                ).fetchone()
                if row is not None and str(row["expires_at"]) > now:
                    keys = set(row.keys())
                    prev_turn = int(row["turn_count"] or 0)
                    prev_active = [str(x) for x in _safe_json_list(row["active_skus_json"]) if x]
                    prev_recent = [str(x) for x in _safe_json_list(row["recent_skus_json"]) if x]
                    prev_seg = str(row["customer_segment"] or "unknown")
                    prev_quotes = [
                        dict(x) for x in _safe_json_list(row["quoted_facts_json"]) if isinstance(x, dict)
                    ]
                    prev_disc = [str(x) for x in _safe_json_list(row["last_disclaimers_json"]) if x]
                    prev_needs = (
                        _safe_json_dict(row["consultation_needs_json"])
                        if "consultation_needs_json" in keys
                        else {}
                    )
                else:
                    prev_turn = 0
                    prev_active = []
                    prev_recent = []
                    prev_seg = "unknown"
                    prev_quotes = []
                    prev_disc = []
                    prev_needs = {}

                new_turn = prev_turn + 1
                if clear_active_skus:
                    new_active: list[str] = []
                elif active_skus is not None:
                    new_active = list(dict.fromkeys(s.strip().upper() for s in active_skus if s and s.strip()))[:4]
                else:
                    new_active = prev_active

                merged_recent: list[str] = []
                for sku in [*new_active, *prev_recent]:
                    if sku and sku not in merged_recent:
                        merged_recent.append(sku)
                new_recent = merged_recent[:6]

                if customer_segment in {"retail", "wholesale"}:
                    new_seg = customer_segment
                else:
                    new_seg = prev_seg if prev_seg in {"retail", "wholesale"} else "unknown"

                new_quotes = list(prev_quotes)
                if quoted_fact and isinstance(quoted_fact, dict) and quoted_fact.get("summary"):
                    new_quotes.append(quoted_fact)
                    new_quotes = new_quotes[-6:]

                new_disc = list(prev_disc)
                if disclaimers_sent:
                    for d in disclaimers_sent:
                        if d and d not in new_disc:
                            new_disc.append(d)
                    new_disc = new_disc[-6:]

                if reset_consultation_needs:
                    new_needs = merge_consultation_needs({}, consultation_needs)
                else:
                    new_needs = merge_consultation_needs(prev_needs, consultation_needs)

                conn.execute(
                    """
                    INSERT INTO session_states (
                        team_id, session_id, turn_count, active_skus_json, recent_skus_json,
                        customer_segment, quoted_facts_json, last_disclaimers_json,
                        consultation_needs_json, updated_at, expires_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(team_id, session_id) DO UPDATE SET
                        turn_count = excluded.turn_count,
                        active_skus_json = excluded.active_skus_json,
                        recent_skus_json = excluded.recent_skus_json,
                        customer_segment = excluded.customer_segment,
                        quoted_facts_json = excluded.quoted_facts_json,
                        last_disclaimers_json = excluded.last_disclaimers_json,
                        consultation_needs_json = excluded.consultation_needs_json,
                        updated_at = excluded.updated_at,
                        expires_at = excluded.expires_at
                    """,
                    (
                        team_id,
                        session_id,
                        new_turn,
                        json.dumps(new_active, ensure_ascii=False),
                        json.dumps(new_recent, ensure_ascii=False),
                        new_seg,
                        json.dumps(new_quotes, ensure_ascii=False),
                        json.dumps(new_disc, ensure_ascii=False),
                        json.dumps(new_needs, ensure_ascii=False),
                        now,
                        exp,
                    ),
                )
                conn.commit()
                return SessionState(
                    team_id=team_id,
                    session_id=session_id,
                    turn_count=new_turn,
                    active_skus=new_active,
                    recent_skus=new_recent,
                    customer_segment=new_seg,
                    quoted_facts_cache=new_quotes,
                    last_disclaimers_sent=new_disc,
                    consultation_needs=new_needs,
                    updated_at=now,
                    expires_at=exp,
                )
            except Exception:
                conn.rollback()
                raise
            finally:
                self.db._close_conn(conn)

    def clear_expired(self) -> int:
        now = utc_now_iso()
        with self.db._lock:
            conn = self.db._connect()
            try:
                cur = conn.execute("DELETE FROM session_states WHERE expires_at <= ?", (now,))
                conn.commit()
                return cur.rowcount
            finally:
                self.db._close_conn(conn)
