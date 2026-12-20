"""Customer support escalation detection, marker parsing, and logging service."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from app.config import Settings
from app.db import Database
from app.schemas import EscalationReason
from app.services.integrations.google_sheet import append_support_request_to_sheet

logger = logging.getLogger(__name__)

REASON_HUMAN_REQUEST: EscalationReason = "human_request"
REASON_COMPLAINT: EscalationReason = "complaint"
REASON_UNCERTAIN: EscalationReason = "uncertain"

REASON_LABELS: dict[str, str] = {
    REASON_HUMAN_REQUEST: "Khách yêu cầu gặp nhân viên",
    REASON_COMPLAINT: "Khách phàn nàn",
    REASON_UNCERTAIN: "Bot không chắc chắn",
}

DIRECT_HUMAN_HANDOFF_REPLY = (
    "Dạ, em đã chuyển cho nhân viên hỗ trợ rồi ạ. "
    "Nhân viên bên Siêu Thị DT sẽ liên hệ và hỗ trợ anh/chị trong thời gian sớm nhất nhé!"
)

_IDENTITY_EXCLUSION_RE = re.compile(
    r"(?:"
    r"(?:người(?:\s+thật)?|nguoi(?:\s+that)?|nhân\s+viên|nhan\s+vien)"
    r"\s+hay\s+(?:ai|bot|máy|may|chatbot|robot)"
    r"|(?:ai|bot|máy|may|chatbot|robot)"
    r"\s+hay\s+(?:người(?:\s+thật)?|nguoi(?:\s+that)?|nhân\s+viên|nhan\s+vien)"
    r"|(?:bạn|ban|em|shop)\s+(?:là|la)\s+(?:ai|(?:người|nguoi|nhân\s+viên|nhan\s+vien)\s+hay\s+ai)"
    r")",
    flags=re.IGNORECASE,
)

_DIRECT_HUMAN_REQUEST_PHRASES: tuple[str, ...] = (
    "gặp nhân viên",
    "gap nhan vien",
    "gặp người thật",
    "gap nguoi that",
    "nói chuyện với nhân viên",
    "noi chuyen voi nhan vien",
    "nói chuyện với người thật",
    "noi chuyen voi nguoi that",
    "kết nối nhân viên",
    "ket noi nhan vien",
    "kết nối với nhân viên",
    "ket noi voi nhan vien",
    "kết nối tôi với nhân viên",
    "ket noi toi voi nhan vien",
    "kết nối em với nhân viên",
    "ket noi em voi nhan vien",
    "kết nối anh với nhân viên",
    "ket noi anh voi nhan vien",
    "kết nối chị với nhân viên",
    "ket noi chi voi nhan vien",
    "kết nối mình với nhân viên",
    "ket noi minh voi nhan vien",
    "cần nhân viên hỗ trợ",
    "can nhan vien ho tro",
    "cho tôi nói chuyện với người thật",
    "cho toi noi chuyen voi nguoi that",
    "cho tôi gặp người thật",
    "cho toi gap nguoi that",
    "chuyển nhân viên",
    "chuyen nhan vien",
    "chuyển cho nhân viên",
    "chuyen cho nhan vien",
    "chuyển qua nhân viên",
    "chuyen qua nhan vien",
    "chuyển sang nhân viên",
    "chuyen sang nhan vien",
    "gặp tư vấn viên",
    "gap tu van vien",
    "gặp chủ shop",
    "gap chu shop",
    "gặp quản lý",
    "gap quan ly",
    "gặp tổng đài",
    "gap tong dai",
    "gặp cskh",
    "gap cskh",
    "gặp hỗ trợ viên",
    "gap ho tro vien",
    "gặp nhân viên hỗ trợ",
    "gap nhan vien ho tro",
    "gặp nhân viên tư vấn",
    "gap nhan vien tu van",
    "muốn gặp nhân viên",
    "muon gap nhan vien",
    "cho gặp nhân viên",
    "cho gap nhan vien",
    "cần gặp nhân viên",
    "can gap nhan vien",
    "cho em gặp nhân viên",
    "cho tôi gặp nhân viên",
    "cho anh gặp nhân viên",
    "cho chị gặp nhân viên",
)

_ESCALATION_MARKER_RE = re.compile(
    r"\s*\[ESCALATE\s*:\s*(human_request|complaint|uncertain)\]\s*",
    flags=re.IGNORECASE,
)

ESCALATION_SYSTEM_INSTRUCTION = """# QUY TẮC CHUYỂN NHÂN VIÊN HỖ TRỢ (ESCALATION)
Chỉ gắn đúng MỘT mã đánh dấu ở dòng cuối cùng của câu trả lời trong 3 trường hợp sau:
1. Khách phàn nàn / khiếu nại / không hài lòng (hàng lỗi, giao chậm, sai đơn, giá/chất lượng kém, bực bội, yêu cầu khiếu nại/hoàn tiền):
   - Xin lỗi lịch sự, thể hiện thiện chí, thông báo rõ "Em đã chuyển cho nhân viên hỗ trợ..." và kết thúc câu trả lời bằng dòng riêng:
     [ESCALATE:complaint]
2. Câu hỏi liên quan đến Siêu Thị DT (sản phẩm, đơn hàng, giá, khuyến mãi, chính sách...) nhưng kho kiến thức KHÔNG có thông tin hoặc bạn KHÔNG CHẮC CHẮN:
   - Nói thẳng chưa có đủ thông tin, thông báo rõ "Em đã chuyển cho nhân viên hỗ trợ..." và kết thúc câu trả lời bằng dòng riêng:
     [ESCALATE:uncertain]
3. Khách có yêu cầu gián tiếp muốn gặp người thật / nhân viên hỗ trợ:
   - Thông báo rõ "Em đã chuyển cho nhân viên hỗ trợ..." và kết thúc câu trả lời bằng dòng riêng:
     [ESCALATE:human_request]

KHÔNG ĐƯỢC gắn [ESCALATE:...] khi:
- Câu hỏi ngoài phạm vi Siêu Thị DT (thời tiết, tin tức, sản phẩm thương hiệu khác... -> từ chối lịch sự theo Quy tắc 2).
- Câu hỏi về chữa bệnh / chẩn đoán / điều trị y tế (từ chối và khuyên hỏi bác sĩ theo Quy tắc 4).
- Đã có đủ thông tin trong kho kiến thức để trả lời bình thường."""


def detect_direct_human_request(question: str) -> bool:
    """Return True when the customer explicitly asks to speak with human staff."""
    if not question or not question.strip():
        return False
    normalized = " ".join(question.strip().lower().split())
    if _IDENTITY_EXCLUSION_RE.search(normalized):
        return False
    if detect_handoff_cancel_request(question):
        return False
    return any(phrase in normalized for phrase in _DIRECT_HUMAN_REQUEST_PHRASES)


def detect_handoff_cancel_request(question: str) -> bool:
    """Return True when customer explicitly cancels a pending human-support request (not an order)."""
    if not question or not question.strip():
        return False
    from app.services.rag_service import strip_vietnamese_accents

    ascii_norm = " ".join(strip_vietnamese_accents(question).lower().split())
    if any(k in ascii_norm for k in ("huy don", "bo don", "huy san pham", "bo san pham")):
        return False
    cancel_phrases = (
        "khong can nhan vien nua",
        "thoi khong can nhan vien",
        "khong can gap nhan vien",
        "huy yeu cau ho tro",
        "huy ho tro",
        "huy gap nhan vien",
        "khong can chuyen nhan vien",
        "huy chuyen nhan vien",
        "tu tu van voi chatbot",
        "tu van voi bot duoc roi",
        "chatbot tu van tiep di",
        "khong can nguoi that nua",
    )
    return any(p in ascii_norm for p in cancel_phrases)


def detect_handoff_keep_waiting(question: str) -> bool:
    """Return True when customer explicitly confirms keeping the pending handoff open."""
    if not question or not question.strip():
        return False
    from app.services.rag_service import strip_vietnamese_accents

    ascii_norm = " ".join(strip_vietnamese_accents(question).lower().split())
    keep_phrases = (
        "van muon cho nhan vien",
        "van muon nhan vien",
        "van can nhan vien",
        "tiep tuc cho nhan vien",
        "cho nhan vien xac nhan",
        "van cho nhan vien",
    )
    return any(p in ascii_norm for p in keep_phrases)


def detect_ambiguous_handoff_cancel(question: str) -> bool:
    """Return True for ambiguous cancel wording ('thôi không cần nữa') while handoff is pending."""
    if not question or not question.strip():
        return False
    if detect_handoff_cancel_request(question):
        return False
    from app.services.rag_service import strip_vietnamese_accents

    ascii_norm = " ".join(strip_vietnamese_accents(question).lower().strip(" .!?").split())
    if any(k in ascii_norm for k in ("don hang", "don nay", "san pham")):
        return False
    return ascii_norm in {
        "thoi khong can nua",
        "khong can nua",
        "thoi khoi",
        "thoi khoi di",
        "huy di",
        "thoi huy",
    }


def parse_escalation_marker(text: str) -> tuple[str, EscalationReason | None]:
    """Extract escalation reason from [ESCALATE:...] markers and strip all occurrences."""
    if not text:
        return "", None
    matches = list(_ESCALATION_MARKER_RE.finditer(text))
    reason: EscalationReason | None = None
    if matches:
        raw_reason = matches[-1].group(1).lower()
        if raw_reason == REASON_HUMAN_REQUEST:
            reason = REASON_HUMAN_REQUEST
        elif raw_reason == REASON_COMPLAINT:
            reason = REASON_COMPLAINT
        elif raw_reason == REASON_UNCERTAIN:
            reason = REASON_UNCERTAIN
    cleaned = _ESCALATION_MARKER_RE.sub("", text).strip()
    return cleaned, reason


def ensure_escalation_notice(answer: str, reason: EscalationReason) -> str:
    """Guarantee that an escalated reply informs the customer of the staff handoff."""
    if reason == REASON_HUMAN_REQUEST and not answer.strip():
        return DIRECT_HUMAN_HANDOFF_REPLY
    lowered = answer.lower()
    if "chuyển cho nhân viên" not in lowered and "chuyển sang nhân viên" not in lowered:
        if not answer.strip():
            if reason == REASON_COMPLAINT:
                return (
                    "Dạ, em rất xin lỗi vì sự bất tiện này ạ. "
                    "Em đã chuyển cho nhân viên hỗ trợ để kiểm tra và liên hệ anh/chị trong thời gian sớm nhất nhé!"
                )
            if reason == REASON_UNCERTAIN:
                return (
                    "Dạ, hiện tại em chưa có đủ thông tin chắc chắn về vấn đề này ạ. "
                    "Em đã chuyển cho nhân viên hỗ trợ kiểm tra và phản hồi anh/chị trong thời gian sớm nhất nhé!"
                )
            return DIRECT_HUMAN_HANDOFF_REPLY
        return (
            f"{answer.rstrip()} Em đã chuyển cho nhân viên hỗ trợ để kiểm tra "
            "và liên hệ anh/chị trong thời gian sớm nhất ạ!"
        )
    return answer


def detect_channel(conversation_id: str, explicit_channel: str | None = None) -> str:
    """Resolve support channel from explicit override or conversation ID prefix."""
    if explicit_channel and explicit_channel.strip():
        return explicit_channel.strip()
    return "Messenger" if (conversation_id or "").startswith("fb:") else "API"


def build_escalation_summary(
    question: str,
    recent_rows: list[dict[str, Any]],
    max_chars: int = 500,
) -> str:
    """Build a concise summary with the current message and up to last 4 history turns."""
    clean_question = " ".join((question or "").split())
    parts = [f"Khách nhắn: {clean_question}"]

    context_items: list[str] = []
    for row in recent_rows[-4:]:
        content = " ".join(str(row.get("content", "") or "").split())
        if not content:
            continue
        role = row.get("role")
        speaker = "Khách" if role == "user" else ("Bot" if role == "assistant" else str(role or "Khác"))
        context_items.append(f"{speaker}: {content}")

    if context_items:
        parts.append(f"Ngữ cảnh gần nhất: {' | '.join(context_items)}")

    summary = "\n".join(parts)
    if max_chars <= 0:
        return ""
    if len(summary) > max_chars:
        if max_chars <= 3:
            return summary[:max_chars]
        return summary[: max_chars - 3].rstrip() + "..."
    return summary


class EscalationService:
    """Coordinates cooldown deduplication, Google Sheet sync, and SQLite persistence."""

    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    def record_escalation(
        self,
        *,
        team_id: str,
        user_id: str,
        conversation_id: str,
        reason: EscalationReason,
        customer_message: str,
        recent_rows: list[dict[str, Any]],
        channel: str | None = None,
    ) -> dict[str, Any]:
        """Deduplicate within cooldown window, sync to Google Sheet, and store in SQLite."""
        cooldown_minutes = max(0, int(self.settings.escalation_cooldown_minutes))
        if cooldown_minutes > 0:
            since_iso = (
                datetime.now(timezone.utc) - timedelta(minutes=cooldown_minutes)
            ).isoformat()
            is_duplicate = self.db.has_recent_escalation(
                team_id,
                user_id,
                conversation_id,
                since_iso=since_iso,
                only_sheet_synced=bool(self.settings.enable_google_sheet),
            )
            if is_duplicate:
                logger.info(
                    "Deduplicated escalation for team=%s user=%s conv=%s reason=%s",
                    team_id,
                    user_id,
                    conversation_id,
                    reason,
                )
                return {"deduplicated": True, "sheet_synced": False}

        resolved_channel = detect_channel(conversation_id, explicit_channel=channel)
        reason_label = REASON_LABELS.get(reason, reason)
        summary = build_escalation_summary(customer_message, recent_rows)

        try:
            sheet_synced, sheet_error = append_support_request_to_sheet(
                self.settings,
                user_id=user_id,
                conversation_id=conversation_id,
                channel=resolved_channel,
                reason_label=reason_label,
                content_and_summary=summary,
            )
        except Exception as exc:
            logger.exception("Unexpected error syncing support escalation to Google Sheet")
            sheet_synced, sheet_error = False, str(exc)

        record = self.db.create_support_escalation(
            team_id=team_id,
            user_id=user_id,
            conversation_id=conversation_id,
            channel=resolved_channel,
            reason=reason,
            customer_message=customer_message,
            summary=summary,
            sheet_synced=sheet_synced,
            sheet_error=sheet_error,
        )
        return {
            "deduplicated": False,
            "sheet_synced": sheet_synced,
            "sheet_error": sheet_error,
            "record": record,
        }
