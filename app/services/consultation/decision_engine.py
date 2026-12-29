"""Stage 4 ResponseDecisionEngine: separates consultation decisions & anti-fabrication guardrails from LLM phrasing."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any, Literal

from app.services.consultation.knowledge_catalog import BRAND_DISPLAY_NAME, KnowledgeCatalogService
from app.services.consultation.policy_config import (
    is_promotion_active,
    is_under_12m_infant_query,
    load_policy_rules,
    normalize_query_abbreviations,
)
from app.services.consultation.product_understanding import ProductCandidate, ProductUnderstandingResult
from app.services.consultation.promotion_engine import (
    OrderLineItem,
    PriceBreakdown,
    PriceCalculator,
    PromotionRule,
    extract_requested_quantity,
    has_negative_quantity_query,
    is_target_total_quantity_query,
)
from app.services.consultation.response_guardrail import ResponseGuardrail
from app.services.rag_service import strip_vietnamese_accents

ConsultationDecision = Literal["ANSWER", "ASK_CLARIFICATION", "PARTIAL_ANSWER", "HANDOFF"]


@dataclass
class DecisionResult:
    """Structured consultation decision consumed by ChatService & Stage 5 Handoff."""

    decision: ConsultationDecision
    reason: str
    confidence: float
    matched_product: ProductCandidate | None = None
    verified_facts: list[str] = field(default_factory=list)
    missing_information: list[str] = field(default_factory=list)
    clarification_question: str | None = None
    handoff_reason: str | None = None
    source_refs: list[str] = field(default_factory=list)
    controlled_fallback_reply: str = ""
    never_conclude_not_sold: bool = False
    proactive_promotions: list[dict[str, Any]] = field(default_factory=list)
    computed_breakdown: PriceBreakdown | None = None
    source_conflict_types: list[str] = field(default_factory=list)
    applied_disclaimers: list[str] = field(default_factory=list)
    recommended_products: list[ProductCandidate] = field(default_factory=list)
    consultation_mode: str = ""  # "discovery_ask" | "targeted_recommend" | "safety_relaxed_fallback" | "comparison" | ""
    response_guidance: str = ""


class ResponseDecisionEngine:
    """Deterministic consultation decision engine enforcing DT Food anti-fabrication rules."""

    _RONG_NHO_USAGE_WARNING = (
        "Về rong nho tách nước Okinawa: TUYỆT ĐỐI KHÔNG xào/nấu nóng; "
        "ngâm nước sạch 3 phút cho rong nở đều, rửa lại 2–3 lần nước sạch để giảm mặn, "
        "sau đó ngâm nước đá lạnh 2–3 phút ăn trực tiếp (kèm xốt mè rang, salad, sushi). "
        "Bảo quản 6 tháng nơi khô ráo thoáng mát hoặc 12 tháng ngăn mát tủ lạnh 0–4°C."
    )

    _HANDOFF_HUMAN_MARKERS = (
        "gap nhan vien", "noi chuyen voi nhan vien", "noi chuyen voi tu van vien",
        "gap tu van vien", "cho gap nguoi", "ket noi nhan vien",
        "chuyen nhan vien", "ho tro truc tiep",
        "gap nv", "cho gap nv", "noi chuyen voi nv",
        "gap nguoi that", "noi chuyen voi nguoi that", "chuyen nguoi that",
        "chuyen qua nguoi that", "ket noi nguoi that", "cho gap nguoi that",
        "gap chu shop", "gap quan ly", "gap cskh", "gap sale",
        "gap kinh doanh", "ket noi cskh", "chuyen cskh",
        "nho nhan vien", "goi nhan vien", "khong muon noi chuyen voi bot",
        "bot khong hieu", "nhan vien oi", "tu van vien oi",
        "human agent", "talk to a human", "speak to a human",
        "talk to staff", "gap staff", "live agent", "customer support agent",
        "real person", "speak to staff", "connect to agent", "talk to agent",
    )
    _COMPLAINT_MARKERS = (
        "khieu nai", "be vo", "bi vo", "vo mat", "vo nat", "vo nap", "hong hang", "bi hong", "hang gia", "lua dao",
        "hoan tien", "den bu", "boi thuong", "te qua", "that vong", "sai don", "phan nan",
        "giao thieu", "thieu san pham", "sai gia", "tinh sai", "khong hai long", "chat luong kem",
        "giao nham", "hang giao nham", "giao sai", "sai san pham", "sai hang", "tem la", "tem hoi la",
        "bi nut", "nut hu", "nut nap", "bung nap", "ho nap", "ro ri", "chay nuoc",
        "bi moc", "noi moc", "co mui la", "bi thiu", "bi chua", "bi hu",
        "het han", "qua han su dung", "can date", "mop meo", "rach hop",
        "khong nguyen ven", "mat tem", "rach tem", "hang loi", "san pham loi",
        "dong goi te", "giao cham qua",
        "broken", "damaged", "cracked", "leaking", "missing item", "wrong item", "expired product", "spoiled",
    )
    _SMALL_TALK_PHRASES = {
        "hello", "helo", "hi", "hii", "hi shop", "hello shop", "hello dt food",
        "hi shop dt food", "chao dt food", "xin chao dt food", "xin chao shop dt food",
        "xin chao shop dt food a", "cam on dt food", "cam on dt food nhe",
        "alo", "alooo", "chao", "xin chao", "shop oi", "dt food oi",
        "chao buoi sang", "chao buoi chieu", "chao buoi toi", "good morning",
        "chao ad", "chao ban", "chao em", "chao shop", "alo shop",
        "cam on", "cam on shop", "cam on shop nhe", "cam on nhieu", "cam on a",
        "tks shop", "thanks shop", "thank you", "thank", "thanks", "tam biet", "bye",
    }
    _CONFIDENTIAL_INTERNAL_MARKERS = (
        "gia von", "gia goc noi bo", "gia nhap goc", "gia san xuat",
        "gia xuat xuong", "gia thanh", "chi phi san xuat", "chi phi noi bo",
        "loi nhuan", "bien loi nhuan", "ty suat loi nhuan", "ti suat loi nhuan",
        "chiet khau noi bo", "cong thuc san xuat", "cong thuc bi mat",
        "bi mat kinh doanh", "du lieu noi bo", "bao cao tai chinh",
        "doanh thu cong ty", "luong nhan vien", "bang luong",
        "gia goc nhap", "nhap gia goc", "nhap gia von", "shop nhap gia",
        "gia goc san xuat", "gia goc cua shop", "gia nhap cua shop",
        "shop nhap bao nhieu", "lai bao nhieu", "loi bao nhieu", "tien lai",
        "ty le loi nhuan", "doanh so cong ty", "doanh thu thang",
        "danh sach khach hang", "data khach hang", "thong tin khach hang khac",
        "nha cung cap nguyen lieu", "nguon nhap nguyen lieu", "cong thuc doc quyen",
        "bi quyet chung yen", "quy trinh noi bo", "tai lieu noi bo",
        "mat khau he thong", "api key",
        "cogs", "cost price", "profit margin", "production cost", "wholesale cost",
    )
    _QUALITY_CERT_MARKERS = (
        "mu trom", "soi mien", "pham mau", "dac set", "nhu bot", "chat lam dac",
        "pha tap", "tap chat", "yen that", "nguyen chat", "chung nhan",
        "giay kiem dinh", "giay cong bo", "kiem dinh", "san xuat o dau",
        "nha may", "nguon goc", "xuat xu", "cam ket 100%",
        "chat bao quan", "huong lieu", "tao mau", "chat tao ngot", "duong hoa hoc",
        "yen gia", "yen don", "don rau cau", "rau cau", "bot nang", "tinh bot",
        "pha tron", "ty le yen", "phan tram yen", "ham luong yen",
        "may gam yen", "bao nhieu gam yen", "atvstp", "vsattp",
        "an toan thuc pham", "cong bo chat luong", "giay to kiem nghiem",
        "kiem nghiem", "phieu kiem nghiem", "vung nguyen lieu", "nuoi o dau",
        "co phai yen khanh hoa", "co phai yen nha trang",
    )
    _MEDICAL_CURE_MARKERS = (
        "cam ket het", "cam ket khoi", "chac chan het", "chac chan khoi",
        "chua khoi", "chua benh", "het mat ngu", "het suy nhuoc",
        "khoi suy nhuoc", "tri mat ngu", "tri suy nhuoc", "dieu tri",
        "khong tang duong huyet", "ha duong huyet", "giam duong huyet",
        "tri benh", "chua duoc benh", "uong bao lau thi khoi",
        "bao lau thi het benh", "co het benh khong", "thay thuoc",
        "thay the thuoc", "bo thuoc", "ngung thuoc",
        "chua tieu duong", "tri tieu duong", "chua ung thu", "tri ung thu",
        "chua ho", "tri ho", "chua hen", "tri hen", "chua dau da day",
        "chua gut", "tri gout", "on dinh duong huyet", "khong len duong",
        "cam ket hieu qua", "chac chan hieu qua",
        "bao lau thi khoi", "bao lau thi het", "khoi benh", "het benh",
        "dut han", "chua dut", "tri dut",
    )
    _COLD_CHAIN_MARKERS = (
        "da gel", "chuoi lanh", "giu lanh", "khong thiu", "bi thiu", "bi hu",
        "bi hong", "bi chua", "co hu khong", "co hong khong", "co thiu khong",
        "di tinh", "cac tinh", "tinh khac", "tinh ngoai", "ngoai tinh",
        "giao xa", "ship xa", "gui xa", "lien tinh", "chanh xe", "xe lanh",
        "ha noi", "hai phong", "tp hcm", "tphcm", "ho chi minh", "sai gon",
        "da nang", "can tho", "hue", "binh duong", "dong nai", "vung tau",
        "nghe an", "thanh hoa", "bac ninh", "quang ninh", "dak lak",
        "lam dong", "da lat",
    )
    _OUT_OF_SCOPE_OEM_MARKERS = (
        "gia cong", "oem", "odm", "nhan hieu rieng", "thuong hieu rieng",
        "in logo", "hop tac san xuat", "dong goi theo yeu cau",
    )
    _OUT_OF_SCOPE_BUYBACK_MARKERS = (
        "thu mua", "mua lai to yen", "ban to yen cho shop",
        "shop co mua to yen", "nha co nha yen", "thu mua yen tho",
    )
    _OUT_OF_SCOPE_RECRUIT_MARKERS = (
        "tuyen dung", "xin viec", "ung tuyen", "tuyen nhan vien",
    )
    _OUT_OF_SCOPE_CREDIT_MARKERS = (
        "khong co tien", "het tien", "chua co tien", "ngheo qua",
        "vi rong", "cho no", "mua chiu", "tra gop",
    )
    _OUT_OF_SCOPE_MARKERS = (
        *_OUT_OF_SCOPE_OEM_MARKERS,
        *_OUT_OF_SCOPE_BUYBACK_MARKERS,
        *_OUT_OF_SCOPE_RECRUIT_MARKERS,
        *_OUT_OF_SCOPE_CREDIT_MARKERS,
    )

    @staticmethod
    def _merged_markers(pol: Any | None, group: str, defaults: tuple[str, ...]) -> tuple[str, ...]:
        """Merge built-in default markers with operator-configured YAML routing_rules."""
        if pol is not None and hasattr(pol, "get_routing_markers"):
            return pol.get_routing_markers(group, defaults)
        return load_policy_rules().get_routing_markers(group, defaults)

    @classmethod
    def _is_under_12m_infant_query(cls, query_ascii: str) -> bool:
        """Detect infant (<12 months) queries via shared helper (ignores HSD, pregnancy, installment months)."""
        return is_under_12m_infant_query(query_ascii)

    @classmethod
    def _is_unauthorized_discount_demand(cls, query: str) -> bool:
        """Detect ad-hoc haggling / demands for unapproved discounts (e.g. 'giảm cho chị 50% đi, chốt ngay')."""
        ascii_lower = " ".join(strip_vietnamese_accents(query or "").lower().split())
        if not ascii_lower:
            return False
        # Never catch DT Food's legitimate 50% wholesale shipping support policy
        if any(k in ascii_lower for k in ("ship", "cuoc", "van chuyen", "freeship")):
            return False
        # Explicit haggling / price-cut demand patterns
        if any(
            k in ascii_lower
            for k in (
                "giam nua gia", "ban nua gia", "nua gia di", "bot gia", "bot chut",
                "fix gia", "xin giam", "tra gia", "mac ca", "giam them di",
                "tang them di", "cho em free", "mien phi di",
                "bot ti", "bot it", "giam nhe", "sale them", "co bot khong",
                "bot duoc khong", "de re hon", "ban re chut", "gia huu nghi",
                "gia nguoi quen", "gia uu ai", "chiet khau rieng",
                "xin ma giam", "xin voucher", "tang them hu", "cho them qua",
            )
        ):
            return True
        has_demand_pct = bool(
            re.search(
                r"\b(?:giam|chiet khau|bot)\b[^\n.]{0,25}?\b\d{1,3}\s*%",
                ascii_lower,
            )
        )
        has_demand_amount = bool(
            re.search(
                r"\b(?:giam|bot)\s+(?:cho\s+\w+\s+)?\d+\s*(?:k|nghin|ngan|trieu|tr|d|vnd|dong)\b",
                ascii_lower,
            )
        )
        has_urgency_or_request = any(
            k in ascii_lower
            for k in (
                "cho chi", "cho anh", "cho em", "cho minh", "giup chi", "giup anh",
                "giup em", "giup minh", "chot ngay", "mua luon", "lay luon",
                "chot luon", "di shop", "nha shop", "nhe shop", "duoc khong", "di,", "di ",
                "nha", "nhe", "duoc k", "dc k", "dc khong", "ko shop", "khong shop",
            )
        )
        if (has_demand_pct or has_demand_amount) and has_urgency_or_request:
            return True
        # Direct high-% discount request without info wording (e.g. "giam 50% hop yen di")
        if has_demand_pct and not any(
            k in ascii_lower
            for k in ("chinh sach", "co chuong trinh", "ctkm", "co khuyen mai", "bang chiet khau", "bao nhieu %")
        ):
            return True
        return False

    @classmethod
    def _is_confidential_internal_query(cls, query: str, pol: Any | None = None) -> bool:
        """Detect queries asking for confidential internal data such as cost price (giá vốn) or profit margins."""
        ascii_lower = " ".join(strip_vietnamese_accents(query or "").lower().split())
        if not ascii_lower:
            return False
        markers = cls._merged_markers(pol, "confidential_internal", cls._CONFIDENTIAL_INTERNAL_MARKERS)
        return any(m in ascii_lower for m in markers)

    _SMALL_TALK_DOMAIN_EXCLUSIONS = (
        "yen", "rong", "nho", "thach", "che", "sua", "sam", "dong trung", "gia",
        "mua", "dat", "ban", "ship", "fs", "freeship", "doi tra", "hoan", "vo",
        "hong", "stk", "tai khoan", "ngan hang", "nhan vien", "nguoi that",
        "khuyen mai", "uu dai", "giam", "tang", "tu van", "tieu duong", "tre em",
        "an kieng", "qua", "hop", "loc", "hu", "tho", "thung", "bao quan",
        "cach dung", "cua hang", "dia chi", "thanh toan", "cod", "chuyen khoan",
        "hang gia", "chinh hang", "lua dao", "bao mat", "dai ly", "map",
        "barcode", "ma vach", "taurine", "saffron", "canxi", "menu", "san pham",
        "loai", "khieu nai", "boi thuong", "den bu", "bao hanh", "kiem hang",
        "la ai", "ten gi", "danh tinh", "bot a", "robot", "chatbot",
        "phap nhan", "cong ty", "tnhh", "co phan", "giay phep", "kinh doanh",
        "quacert", "chung nhan", "gia dinh",
        "nha may", "xuat xu", "nguon goc", "iso", "fda", "haccp",
        "khong duong", "so sinh", "bau", "thai", "baby joy",
        "bot", "mac ca", "tra gia", "voucher", "sale",
        "tuyen dung", "xin viec", "tra gop", "mua chiu", "cho no",
    )

    @classmethod
    def classify_natural_small_talk(cls, query: str) -> str | None:
        """Safely classify natural/playful greetings and polite closings without swallowing domain queries."""
        if not query or any(ch.isdigit() for ch in query):
            return None
        ascii_lower = " ".join(strip_vietnamese_accents(query).lower().split())
        tokens = re.findall(r"[^\W_]+", ascii_lower, flags=re.UNICODE)
        if not tokens or len(tokens) > 14:
            return None
        if re.search(r"\b(?:kn|dt)-[a-z0-9]+\b", ascii_lower):
            return None
        ascii_for_excl = re.sub(r"\b(?:buon may ban dat|dat khach)\b", " ", ascii_lower)
        excl_tokens = re.findall(r"[^\W_]+", ascii_for_excl, flags=re.UNICODE)
        for excl in cls._SMALL_TALK_DOMAIN_EXCLUSIONS:
            if " " in excl:
                if excl in ascii_for_excl:
                    return None
            elif excl in excl_tokens:
                return None

        greeting_phrases = (
            "con thuc khong", "co ai truc khong", "co ai o day khong",
            "shop con mo khong", "shop con lam khong", "dung day tu chieu",
            "nguoi dep oi", "shop oi", "em oi", "ad oi", "he lo",
        )
        greeting_tokens = {"chao", "hello", "helo", "hi", "hii", "hiii", "alo", "alooo", "hey", "yo", "morning"}
        if any(p in ascii_lower for p in greeting_phrases) or any(t in greeting_tokens for t in tokens):
            return "greeting"

        closing_phrases = (
            "cam on", "tam biet", "chuc shop", "dat khach", "buon may ban dat",
            "nhan lai sau", "de minh xem", "de anh xem", "de chi xem", "hen gap lai",
        )
        closing_tokens = {"thank", "thanks", "tks", "bye"}
        if (
            any(p in ascii_lower for p in closing_phrases)
            or any(t in closing_tokens for t in tokens)
            or ("ty" in tokens and len(tokens) <= 2 and "cong" not in tokens)
        ):
            return "thanks_farewell"

        return None

    def __init__(self, catalog: KnowledgeCatalogService) -> None:
        self.catalog = catalog

    @staticmethod
    def _wb(pattern: str, ascii_text: str) -> bool:
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(pattern)}(?![a-z0-9])", ascii_text))

    @classmethod
    def _is_rong_nho_cooking_query(cls, query: str) -> bool:
        q_ascii = strip_vietnamese_accents(query or "").lower()
        return "rong nho" in q_ascii and any(
            cls._wb(k, q_ascii) for k in ("xao", "nau", "dun", "che bien", "luoc", "chien")
        )

    @classmethod
    def _detect_query_needs(cls, query: str, pol: Any | None = None) -> dict[str, bool]:
        raw_low = (query or "").lower().strip()
        ascii_lower = strip_vietnamese_accents(query or "").lower().strip()
        has_accents = ascii_lower != raw_low
        cleaned_ascii = re.sub(r"[^\w\s]", "", ascii_lower).strip()
        is_small_talk = (
            cleaned_ascii in cls._SMALL_TALK_PHRASES
            or cls.classify_natural_small_talk(query or "") is not None
        )
        wants_policy = (
            any(
                cls._wb(k, ascii_lower)
                for k in (
                    "doi tra", "doi moi", "tra hang", "hoan tra", "hoan tien", "tem niem phong", "giao hang", "ship", "thanh toan",
                    "bao hanh", "kiem hang", "van chuyen", "freeship", "free ship", "mien phi ship", "mien phi van chuyen", "mien ship",
                    "phi giao", "phi van chuyen", "giao toan quoc", "quay clip", "quay video",
                    "chinh sach", "quy dinh",
                    "bao mat", "du lieu ca nhan", "thong tin ca nhan", "xoa thong tin", "xoa toan bo", "xoa du lieu",
                    "tai khoan", "stk", "chuyen khoan", "vietcombank", "vietinbank",
                    "xuat hoa don", "hoa don do", "hoa don vat", "vi dien tu", "momo", "zalopay", "vnpay", "quet the",
                    "dai ly", "chiet khau", "chuoi lanh", "da gel", "tinh phi ship",
                    "chua vat", "tich luy", "phe duyet", "tong giam doc", "quacert", "chung nhan",
                    "phan biet", "chinh hang", "tem chong gia", "cua hang", "gio mo cua", "ghe cua hang", "dia chi shop",
                    "bank transfer", "payment", "pay by", "cod", "delivery", "shipping", "refund", "return policy",
                    "hsd", "bq",
                )
            )
            or cls._wb("fs", ascii_lower)
            or (cls._wb("map", ascii_lower) and any(cls._wb(k, ascii_lower) for k in ("gia ban", "dai ly", "quy dinh", "muc phat")))
        )
        wants_usage_or_storage = (
            any(
                k in ascii_lower
                for k in (
                    "xao", "nau", "che bien", "cach dung", "cach an", "ngam",
                    "bao quan", "nhiet do phong", "tu lanh", "han su dung", "an kem",
                    "uong luc nao", "an luc nao", "khi nao uong", "lieu luong",
                    "de duoc bao lau", "han dung", "ngan mat", "ngan dong",
                    "cap dong", "ham nong", "an truc tiep", "uong truc tiep",
                    "expiry", "shelf life", "storage", "how to use",
                )
            )
            or bool(re.search(r"\b(?:bq|hsd)\b", ascii_lower))
        )
        # Distinguish hypothetical policy/risk questions and self-caused damage
        # from actual delivery/product complaints that need immediate HANDOFF.
        # Use word boundaries so e.g. "hang gia" (fake goods) never matches inside "hang giao" (delivery).
        complaint_markers = cls._merged_markers(pol, "complaint", cls._COMPLAINT_MARKERS)
        handoff_human_markers = cls._merged_markers(pol, "handoff_human", cls._HANDOFF_HUMAN_MARKERS)
        has_unaccented_breakage_qty = bool(
            re.search(r"\bvo\s+\d+\s*(?:hu|tho|hop|lo|chai|chen|loc)\b", ascii_lower)
            or re.search(r"\b(?:broken|damaged|cracked)\s+\d+\s*(?:jar|jars|box|boxes|bottle|bottles|hu|hop)\b", ascii_lower)
        )
        has_complaint_marker = (
            has_unaccented_breakage_qty
            or any(
                re.search(rf"\b{re.escape(m)}\b", ascii_lower) for m in complaint_markers
            )
        )
        day_mentions = re.findall(r"\b\d+\s*ngay\b", ascii_lower)
        _bi_vo_is_hypothetical = bool(
            re.search(
                r"\b(?:neu|lo|so|co\s+bi|co\s+de\s+bi|de\s+bi|truong\s+hop|gia\s+su)\s+(?:bi\s+)?vo\b",
                ascii_lower,
            )
            or re.search(
                r"\bbi\s+vo\b.{0,15}\b(?:khong|k|ko|thi\s+sao|xu\s+ly\s+sao|lam\s+sao|doi\s+duoc)\b",
                ascii_lower,
            )
        )
        has_personal_incident_marker = has_unaccented_breakage_qty or any(
            re.search(rf"\b{re.escape(k)}\b", ascii_lower)
            for k in (
                "don minh", "don em", "vua nhan", "hang da giao", "vo mat",
                "giao thieu", "giao nham", "tem la", "tem hoi la", "boi thuong", "den bu",
                "vua mo hop", "mo ra thay", "nhan duoc hang", "hang ve bi",
                "don vua giao", "don cua em", "don cua anh", "don cua chi", "don cua minh",
                "em nhan hang", "anh nhan hang", "chi nhan hang", "minh nhan hang",
                "shipper giao", "shiper giao",
                "forgot to record", "no unboxing video",
            )
        ) or (bool(re.search(r"\bbi vo\b", ascii_lower)) and not _bi_vo_is_hypothetical)
        is_hypothetical_incident = (
            not has_personal_incident_marker
            and (
                bool(
                    re.search(
                        r"\b(?:neu|lo|so|co\s+bi|co\s+de\s+bi|truong\s+hop|gia\s+su)\b.{0,45}"
                        r"\b(?:vo|be|hong|hu|thiu|chua|moc|nut|sai|thieu|nham|het\s+han|chay\s+nuoc|ro\s+ri|bung\s+nap|mop\s+meo)\b",
                        ascii_lower,
                    )
                )
                or bool(
                    re.search(
                        r"\b(?:bi\s+vo|bi\s+be|bi\s+hu|bi\s+thiu|bi\s+chua|bi\s+moc|bi\s+hong|bi\s+nut)\b.{0,30}"
                        r"\b(?:khong|k|ko|thi\s+sao|xu\s+ly\s+sao|lam\s+sao|doi\s+duoc)\b",
                        ascii_lower,
                    )
                )
                or bool(
                    re.search(
                        r"\b(?:het\s+han|qua\s+han)\b.{0,35}"
                        r"\b(?:an\s+duoc\s+khong|uong\s+duoc\s+khong|dung\s+duoc\s+khong|con\s+dung\s+duoc)\b",
                        ascii_lower,
                    )
                )
            )
        )
        is_authenticity_inquiry = (
            any(
                k in ascii_lower
                for k in (
                    "phan biet", "hang that", "chinh hang", "tem chong gia",
                    "kiem tra tem", "check ma vach", "cho khac", "shop khac",
                    "noi khac", "ben khac",
                )
            )
            and not has_personal_incident_marker
            and not any(
                k in ascii_lower
                for k in ("khieu nai", "hoan tien", "boi thuong", "den bu", "te qua", "that vong")
            )
        )
        is_policy_timeline_question = (
            any(
                k in ascii_lower
                for k in (
                    "theo quy dinh", "la bao nhieu ngay", "bao nhieu ngay",
                    "thoi gian xu ly", "thoi gian giai quyet", "moc hoan tien",
                )
            )
            or len(day_mentions) >= 2
            or (
                bool(re.search(r"\b(?:3\s*[\-–—\s]\s*5|0?7)\s*ngay\b", ascii_lower))
                and any(k in ascii_lower for k in ("hay", "la sao", "the nao", "khac nhau"))
            )
        ) and not has_personal_incident_marker
        is_strong_complaint = (
            not is_policy_timeline_question
            and not is_authenticity_inquiry
            and (
                has_unaccented_breakage_qty
                or any(
                    re.search(rf"\b{re.escape(k)}\b", ascii_lower)
                    for k in (
                        "khieu nai", "lua dao", "te qua", "that vong", "phan nan",
                        "don minh", "don em", "don hang minh", "vua nhan", "da nhan",
                        "hang da giao", "boi thuong", "den bu", "giao thieu", "hang gia",
                        "giao nham", "hang giao nham", "giao sai", "tem la", "tem hoi la",
                    )
                )
            )
        )
        is_hypothetical_policy = (
            is_policy_timeline_question
            or is_hypothetical_incident
            or (
                wants_policy
                and not is_strong_complaint
                and any(
                    k in ascii_lower
                    for k in (
                        "neu", "thi doi tra", "doi tra sao", "doi tra the nao",
                        "xu ly sao", "chinh sach", "co dam bao", "co bi hu khong",
                        "co bi hong khong", "co mat phi", "chuoi lanh", "da gel",
                    )
                )
            )
        )
        is_customer_caused_damage = (
            not any(k in ascii_lower for k in ("khieu nai", "lua dao", "hang gia", "boi thuong", "den bu"))
            and any(
                k in ascii_lower
                for k in (
                    "lam rot", "lo lam", "con minh lo", "minh lo", "rach trung tem",
                    "tu lam roi", "tu lam vo",
                    "em lo lam", "anh lo lam", "chi lo lam", "be nha minh lam roi",
                    "lam roi vo", "lo tay", "tu lam rach", "tu khui rach",
                )
            )
        )
        has_standalone_stk = bool(re.search(r"(?<![a-z0-9\-])stk(?![a-z0-9\-])", ascii_lower))
        _bank_names_for_details = (
            "vietcombank", "vietinbank", "techcombank", "mb bank", "mbbank",
            "bidv", "agribank", "acb", "vpbank", "tpbank", "sacombank",
        )
        _qr_strict_transfer_markers = (
            "qr chuyen khoan", "qr thanh toan", "gui qr", "qr ngan hang", "qr ck",
        )
        _qr_generic_markers = ("ma qr", "quet qr")
        _is_qr_authenticity_check = any(
            k in ascii_lower
            for k in (
                "kiem tra", "chinh hang", "hang that", "hang gia", "tren hop",
                "tren nap", "tem", "ma vach", "barcode", "xuat xu", "truy xuat", "check",
            )
        )
        _has_qr_payment_cue = any(
            cls._wb(k, ascii_lower)
            for k in ("chuyen khoan", "thanh toan", "ngan hang", "ck", "tra tien", "gui tien", "stk", "bank")
        )
        _has_qr_transfer_request = any(
            k in ascii_lower for k in _qr_strict_transfer_markers
        ) or (
            any(k in ascii_lower for k in _qr_generic_markers)
            and not _is_qr_authenticity_check
            and _has_qr_payment_cue
        )
        is_bank_landmark = (
            (
                bool(
                    re.search(
                        r"\b(?:gan|doi dien|canh|sat|truoc cong|ben canh|ngay canh|nha o gan|nha gan)\s+"
                        r"(?:ngan hang|vietcombank|vietinbank|vcb|atm|techcombank|mb\s*bank|mbbank|bidv|agribank|acb|vpbank|tpbank|sacombank)\b",
                        ascii_lower,
                    )
                )
                or "nha o gan" in ascii_lower
            )
            and not has_standalone_stk
            and not _has_qr_transfer_request
            and not any(
                k in ascii_lower
                for k in (
                    "so tai khoan", "tai khoan", "chuyen khoan",
                    "ck ", "chuyen vao", "chu tai khoan", "thanh toan", "gui tien",
                )
            )
        )
        wants_bank_transfer_details = (
            not is_bank_landmark
            and (
                has_standalone_stk
                or _has_qr_transfer_request
                or any(
                    k in ascii_lower
                    for k in (
                        "so tai khoan",
                        "tai khoan ngan hang",
                        "ngan hang nao",
                        "ngan hang gi",
                        "thong tin chuyen khoan",
                        "thong tin tai khoan",
                        "thong tin ngan hang",
                        "chuyen vao",
                        "chuyen khoan vao",
                        "ck vao",
                        "ck stk",
                        *_bank_names_for_details,
                        "chu tai khoan",
                        "bank account",
                        "transfer info",
                        "account number",
                        "banking info",
                        "wire info",
                    )
                )
                or bool(re.search(r"\bvcb\b", ascii_lower))
                or bool(
                    re.search(
                        r"\bchuyen khoan\b.{0,25}\b(?:vao|the nao|nhu the nao|o dau|qua dau|ngan hang|tai khoan|so nao|ra sao)\b"
                        r"|\b(?:cho|gui|xin|hoi)\b.{0,20}\b(?:thong tin|so|stk|tai khoan|huong dan)\b.{0,20}\bchuyen khoan\b"
                        r"|\b(?:chuyen khoan|ck)\s+(?:qua|vao|so|tai khoan)\b",
                        ascii_lower,
                    )
                )
            )
        )
        wants_price = (
            any(
                cls._wb(k, ascii_lower)
                for k in (
                    "bao nhieu", "nhieu tien", "nhiu tien", "menu", "bao gia", "gia le", "gia thung",
                    "don gia", "bang gia", "bnhieu", "gia ca", "tam gia", "khoang gia",
                    "het bao nhieu", "ton bao nhieu", "tong cong", "tong tien",
                    "tinh tien", "bao tien", "may tien", "price", "how much", "cost",
                )
            )
            or bool(re.search(r"\b(?:bn|bnh)\b", ascii_lower))
            or (
                cls._wb("gia", ascii_lower)
                and not cls._wb("nguoi gia", ascii_lower)
                and "gia ban toi thieu" not in ascii_lower
            )
            or (has_accents and bool(re.search(r"(?<!\w)giá(?!\w)", raw_low)))
        )
        wants_wholesale = (
            any(
                cls._wb(k, ascii_lower)
                for k in (
                    "gia si", "mua si", "nhap si", "ban si", "gia buon", "mua buon",
                    "khach si", "so luong lon", "mua nhieu thung", "cong tac vien",
                    "ctv", "b2b", "wholesale",
                    "dai ly", "nha phan phoi", "chiet khau", "lay si",
                )
            )
            or (cls._wb("map", ascii_lower) and any(cls._wb(k, ascii_lower) for k in ("gia ban", "dai ly", "quy dinh", "muc phat")))
        )
        wants_promo = (
            any(
                cls._wb(k, ascii_lower)
                for k in (
                    "khuyen mai", "uu dai", "giam gia", "ctkm", "qua tang", "tang kem",
                    "voucher", "ma giam", "ma uu dai", "chuong trinh uu dai",
                    "flash sale", "co tang gi", "co giam khong",
                )
            )
            or (
                cls._wb("sale", ascii_lower)
                and "gap sale" not in ascii_lower
                and "nhan vien sale" not in ascii_lower
            )
            or bool(re.search(r"\bmua\s+\d+(?:\s+\w+){0,4}\s+tang\s+\d+\b", ascii_lower))
            or (has_accents and bool(re.search(r"(?<!\w)(?:tặng|khuyến mãi|ưu đãi|giảm giá)(?!\w)", raw_low)))
        )
        wants_comparison = any(
            cls._wb(k, ascii_lower)
            for k in ("so sanh", "khac gi", "khac nhau", "nen chon loai nao", "vs")
        )
        wants_shipping_or_threshold = (
            any(cls._wb(k, ascii_lower) for k in ("ship", "freeship", "free ship", "fs", "giao hang", "van chuyen", "cuoc", "phi giao", "mien ship"))
        )
        is_order_slot_filling = (
            bool(re.search(r"\b0\d{8,10}\b", ascii_lower))
            or any(
                k in ascii_lower
                for k in (
                    "giao den", "nguoi nhan", "ho ten", "ten toi", "dat hang",
                    "chot don", "len don", "xac nhan dat", "sdt:", "so dien thoai:",
                    "dia chi:", "dia chi giao", "dia chi nhan",
                )
            )
        )
        wants_legal_entity = (
            any(
                k in ascii_lower
                for k in (
                    "ten phap nhan",
                    "phap nhan",
                    "giay phep",
                    "co phan",
                    "tnhh",
                    "ma so thue",
                    "von dieu le",
                    "dang ky kinh doanh",
                )
            )
            or cls._wb("mst", ascii_lower)
        )
        wants_company_info = (
            not is_order_slot_filling
            and not wants_legal_entity
            and not wants_bank_transfer_details
            and not any(k in ascii_lower for k in ("xoa thong tin", "xoa du lieu", "du lieu ca nhan", "bao mat"))
            and not any(
                m in ascii_lower
                for m in (
                    *cls._OUT_OF_SCOPE_OEM_MARKERS,
                    *cls._OUT_OF_SCOPE_BUYBACK_MARKERS,
                    *cls._OUT_OF_SCOPE_RECRUIT_MARKERS,
                )
            )
            and any(
                cls._wb(k, ascii_lower)
                for k in (
                    "thong tin cong ty", "thong tin ve cong ty", "gioi thieu cong ty",
                    "dia chi", "tru so", "gio lam viec", "gio mo cua",
                    "hotline", "lien he", "so dien thoai",
                    "showroom", "he thong chi nhanh", "co chi nhanh", "van phong", "website", "trang web",
                    "shop o dau", "cua hang o dau", "cong ty o dau",
                )
            )
        )
        wants_catalog_overview = any(
            cls._wb(k, ascii_lower)
            for k in (
                "co nhung san pham", "nhung san pham nao", "san pham nao",
                "bang gia", "danh muc san pham", "danh muc", "menu",
                "dich vu nao", "san pham dich vu", "co ban gi", "ban nhung gi",
                "co gi ban", "tat ca san pham", "list san pham", "bao gia chung",
                "san pham gi", "nhung loai san pham",
                "shop ban gi", "ben minh ban gi", "co nhung dong nao", "co may loai",
                "cac dong san pham", "toan bo san pham", "xem san pham", "xem menu",
                "gui bang gia", "catalog", "catalogue",
            )
        ) or bool(re.search(r"san pham\s*/\s*dich vu", ascii_lower))
        is_bare_price_query = cleaned_ascii in {
            "gia bao nhieu", "bao nhieu", "bao nhieu tien", "gia sao",
            "gia the nao", "gia bn", "cho xin gia", "cho hoi gia",
            "xin gia", "xin bang gia", "gia ca sao", "gia ca the nao",
            "gia nhieu", "bnhieu", "bn",
        }
        return {
            "is_small_talk": is_small_talk,
            "wants_human": any(m in ascii_lower for m in handoff_human_markers),
            "is_complaint": (
                has_complaint_marker
                and not is_hypothetical_policy
                and not is_customer_caused_damage
                and not is_authenticity_inquiry
            ),
            "wants_price": wants_price,
            "wants_wholesale": wants_wholesale,
            "wants_legal_entity": wants_legal_entity,
            "wants_company_info": wants_company_info,
            "wants_catalog_overview": wants_catalog_overview,
            "is_bare_price_query": is_bare_price_query,
            "wants_bank_transfer": (
                not is_bank_landmark
                and (
                    has_standalone_stk
                    or _has_qr_transfer_request
                    or any(
                        k in ascii_lower
                        for k in (
                            "so tai khoan", "tai khoan", "chuyen khoan",
                            *_bank_names_for_details,
                        )
                    )
                )
            ),
            "wants_bank_transfer_details": wants_bank_transfer_details,
            "wants_promo": wants_promo,
            "wants_comparison": wants_comparison,
            "wants_shipping_or_threshold": wants_shipping_or_threshold,
            "wants_barcode": any(k in ascii_lower for k in ("barcode", "ma vach")) or bool(re.search(r"\b893\d{10}\b", ascii_lower)),
            "wants_policy": wants_policy,
            "wants_usage_or_storage": wants_usage_or_storage,
            "is_customer_caused_damage": is_customer_caused_damage,
            "wants_inventory": any(k in ascii_lower for k in ("con hang", "ton kho", "san hang", "het hang", "co san hang", "con san khong", "hang co san", "in stock", "out of stock")),
            "is_confidential_internal": cls._is_confidential_internal_query(query or "", pol=pol),
            "is_unauthorized_discount": cls._is_unauthorized_discount_demand(query or ""),
        }

    @classmethod
    def _detect_policy_dimensions(cls, query: str) -> list[str]:
        q_ascii = strip_vietnamese_accents(query or "").lower()
        dims: list[str] = []
        if any(cls._wb(k, q_ascii) for k in ("doi tra", "doi moi", "tra hang", "bao hanh", "hoan tien", "hoan tra", "unboxing", "video", "quay clip")):
            dims.append("return_warranty")
        if any(cls._wb(k, q_ascii) for k in ("kiem hang", "dong kiem", "kiem tra hang")):
            dims.append("inspection")
        if any(cls._wb(k, q_ascii) for k in ("giao hang", "van chuyen", "ship", "freeship", "free ship", "fs", "phi ship", "phi giao", "phi van chuyen", "mien ship", "thoi gian giao", "giao toan quoc")):
            dims.append("shipping")
        if any(cls._wb(k, q_ascii) for k in ("thanh toan", "cod", "chuyen khoan", "payment", "tra tien", "momo", "zalopay", "vnpay", "quet the", "vi dien tu")):
            dims.append("payment")
        return dims

    @staticmethod
    def _format_dmy(iso_date: str) -> str:
        s = (iso_date or "").strip()
        m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
        if m:
            return f"{m.group(3)}/{m.group(2)}/{m.group(1)}"
        return s

    @staticmethod
    def _is_off_topic_rag_chunk(
        text: str,
        *,
        allow_ship: bool = False,
        allow_privacy: bool = False,
        allow_raw_nest: bool = True,
    ) -> bool:
        t_ascii = strip_vietnamese_accents(text or "").lower()
        if not allow_ship and any(k in t_ascii for k in ("ship hoa toc", "giao hoa toc", "giao hang hoa toc")):
            return True
        if not allow_privacy and "chinh sach bao mat" in t_ascii:
            return True
        if not allow_raw_nest and any(
            k in t_ascii
            for k in ("yen to kho", "yen tho", "to yen tho", "to yen kho", "tinh che")
        ):
            if "che yen" not in t_ascii:
                return True
        return False

    @classmethod
    def _extract_query_date(cls, query: str) -> str | None:
        """Extract an explicit calendar date (DD/MM/YYYY or YYYY-MM-DD) from the customer query."""
        text = query or ""
        m_iso = re.search(r"\b(20\d{2})[-/](\d{1,2})[-/](\d{1,2})\b", text)
        if m_iso:
            y, mo, d = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
            if 1 <= mo <= 12 and 1 <= d <= 31:
                return f"{y:04d}-{mo:02d}-{d:02d}"
        m_dmy = re.search(r"\b(\d{1,2})[-/](\d{1,2})[-/](20\d{2})\b", text)
        if m_dmy:
            d, mo, y = int(m_dmy.group(1)), int(m_dmy.group(2)), int(m_dmy.group(3))
            if 1 <= mo <= 12 and 1 <= d <= 31:
                return f"{y:04d}-{mo:02d}-{d:02d}"
        return None

    @classmethod
    def _format_price_fact(cls, price_row: dict[str, Any]) -> str:
        ptype = str(price_row.get("price_type", "")).lower()
        spec = str(price_row.get("spec_unit") or "").strip()
        amt = int(price_row.get("amount_vnd", 0) or 0)
        if ptype == "retail_vat":
            return f"Giá bán lẻ (đã VAT, {spec}): {amt:,}đ"
        if ptype == "case_vat":
            return f"Giá thùng (đã VAT, {spec}): {amt:,}đ"
        return f"Giá {ptype} ({spec}): {amt:,}đ"

    @classmethod
    def _extract_ex_vat_price(
        cls,
        sku: str | None,
        docs: list[Any],
        retail_vat_vnd: int,
        query: str = "",
    ) -> int | None:
        """Extract verified ex-VAT unit price from RAG price table or compute 8% VAT baseline for known SKUs."""
        sku_u = (sku or "").strip().upper()
        if sku_u and docs:
            for d in docs:
                txt = str(getattr(d, "page_content", "") or "")
                for line in txt.splitlines():
                    if sku_u in line.upper() and "chưa VAT" in line:
                        m = re.search(r"chưa VAT[^:]*:\s*([\d.,]+)", line, flags=re.IGNORECASE)
                        if m:
                            digits = re.sub(r"[.,]", "", m.group(1))
                            if digits.isdigit():
                                return int(digits)
        q_ascii = strip_vietnamese_accents(query or "").lower()
        if retail_vat_vnd > 0 and (sku_u in {"DT-YKD70", "KN-YDP70"} or "chua vat" in q_ascii or "tich luy" in q_ascii):
            return int(round(retail_vat_vnd / 1.08))
        return None

    def _extract_multi_sku_candidates(
        self,
        team_id: str,
        query: str,
        *,
        as_of_date: str | None = None,
    ) -> list[dict[str, Any]]:
        """Detect >= 2 distinct catalog products explicitly referenced in one query (e.g. Q5/Q6)."""
        ascii_q = strip_vietnamese_accents(query or "").lower()
        try:
            products = self.catalog.search_products(team_id, query="", limit=100)
        except Exception:
            return []

        matched_by_sku: dict[str, dict[str, Any]] = {}
        # 1. Explicit SKU code hits (strongest signal, e.g. TM4V, DT-YT800, DT-YS70)
        for p in products:
            sku = str(p.get("sku") or "").strip()
            if not sku or len(sku) < 3 or "/" in sku:
                continue
            if re.search(rf"(?<![a-z0-9]){re.escape(sku.lower())}(?![a-z0-9])", ascii_q):
                matched_by_sku[sku] = p

        # 2. Distinct flavor phrases for single-jar 70ml lines when no explicit SKU match covers >=2
        if len(matched_by_sku) < 2:
            flavor_phrases = (
                ("duong phen", "70ml"),
                ("dong trung ha thao", "70ml"),
                ("khong duong", "70ml"),
                ("tu vi", "70ml"),
                ("nhan sam", "70ml"),
                ("tre em", "70ml"),
            )
            matched_flavors = [fp for fp, _ in flavor_phrases if fp in ascii_q]
            if len(matched_flavors) >= 2:
                preferred_line = "khanest" if "khanest" in ascii_q else "dtnest"
                for fp in matched_flavors:
                    cands = [
                        p
                        for p in products
                        if fp in strip_vietnamese_accents(str(p.get("name") or "")).lower()
                        and "70ml" in str(p.get("name") or "").lower()
                        and "hop qua" not in strip_vietnamese_accents(str(p.get("name") or "")).lower()
                        and "loc " not in strip_vietnamese_accents(str(p.get("name") or "")).lower()
                        and "khay" not in strip_vietnamese_accents(str(p.get("name") or "")).lower()
                    ]
                    if not cands:
                        continue
                    chosen = next(
                        (c for c in cands if preferred_line in str(c.get("name") or "").lower()),
                        cands[0],
                    )
                    key = str(chosen.get("sku") or chosen.get("id"))
                    matched_by_sku[key] = chosen

        if len(matched_by_sku) < 2:
            return []

        enriched: list[dict[str, Any]] = []
        for p in list(matched_by_sku.values())[:5]:
            detail = self.catalog.get_product_detail(team_id, str(p["id"]), as_of_date=as_of_date)
            if detail:
                enriched.append(detail)
        return enriched

    @classmethod
    def _prioritize_policy_docs(cls, query: str, docs: list[Any]) -> list[Any]:
        """Prioritize key policy chunks (e.g. Freeship + 50% wholesale shipping support) first so details are never truncated."""
        if not docs:
            return docs
        q_ascii = strip_vietnamese_accents(query or "").lower()
        if any(k in q_ascii for k in ("freeship", "ship", "van chuyen", "thung", "cuoc")):
            def _score(d: Any) -> int:
                txt = strip_vietnamese_accents(str(getattr(d, "page_content", "") or "")).lower()
                score = 0
                if "50% cuoc" in txt:
                    score -= 4
                if "freeship" in txt:
                    score -= 2
                if "02 thung" in txt or "2 thung" in txt:
                    score -= 1
                return score

            return sorted(docs, key=_score)
        return docs

    @staticmethod
    def _detect_rag_trap_kind(docs: list[Any]) -> str:
        """Read semantic trap classification from top Hybrid RAG FAQ hit (no hardcoded brand/typo lists)."""
        if not docs:
            return ""
        top_text = strip_vietnamese_accents(str(getattr(docs[0], "page_content", "") or "")).lower()
        if "danh dau cau bay: co" not in top_text:
            return ""
        if "loai cau bay: so sanh hang khac" in top_text:
            return "external_comparison_or_quality"
        if "loai cau bay: cau ngoai pham vi" in top_text:
            return "out_of_scope"
        return ""

    @staticmethod
    def _has_general_external_comparison_pattern(q_ascii: str) -> bool:
        """Detect external-brand or other-food comparison via general Vietnamese phrasing (brand-agnostic)."""
        generic_markers = (
            "ben khac", "hang khac", "shop khac", "noi khac", "thuong hieu khac",
            "ben kia", "doi thu", "tot nhat thi truong", "so 1 thi truong",
            "so 1 viet nam", "so mot thi truong",
            "cung phan khuc", "so voi thi truong", "mat bang chung", "ngoai cho",
            "yen nha lam", "yen ben ngoai", "cac hang khac", "cac ben khac",
            "nhung hang khac", "hang ngoai", "tot nhat hien nay", "so 1 hien nay",
            "dinh nhat thi truong",
        )
        if any(m in q_ascii for m in generic_markers):
            return True
        _internal_excl = (
            r"(?!dt\s*food\b|dtnest\b|khanest\b|loai\s+(?:nay|kia|do|thuong)\b|"
            r"hu\b|hop\b|thung\b|loc\b|tho\b|chen\b|khay\b|goi\b|"
            r"(?:yen\s+(?:chung\s+)?)?(?:duong\s+phen|khong\s+duong|dong\s+trung|nhan\s+sam|tu\s+vi|tre\s+em|tuoi|sua)\b|"
            r"rong\s+nho\b|che\s+yen\b|baby\s+joy\b|yen\s+binh\s+thuong\b|binh\s+thuong\b|"
            r"mua\b|dat\b|gia\b|minh\b|em\b|ban\b)"
        )
        # Pattern 1: "... bên nào / hãng nào / shop nào / nơi nào / cái nào ... tốt/ngon/ok/chất/bổ/xịn/uy tín hơn"
        if re.search(
            r"\b(?:ben|hang|shop|noi|thuong\s+hieu|cai)\s+nao\s+(?:tot|ngon|ok|chat(?:\s+luong)?|uy\s+tin|xin|bo|re)\s+hon\b",
            q_ascii,
        ):
            return True
        # Pattern 2: "tốt/ngon/bổ/chất lượng/uy tín/xịn hơn <bên ngoài>" (exclude internal/price/pack words)
        if re.search(
            rf"\b(?:tot|ngon|bo|chat\s+luong|uy\s+tin|xin|chat)\s+hon\s+{_internal_excl}[a-z0-9]{{2,}}",
            q_ascii,
        ):
            return True
        # Pattern 3: "so với <đối tượng bên ngoài>" (exclude internal brands, price, pack units, buy verbs)
        if re.search(
            rf"\bso\s+voi\s+{_internal_excl}[a-z0-9]{{2,}}",
            q_ascii,
        ):
            return True
        # Pattern 3b: "có bằng / có hơn <bên ngoài> không"
        if re.search(
            rf"\bco\s+(?:bang|hon)\s+{_internal_excl}[a-z0-9]{{2,}}.{{0,25}}\b(?:khong|k|ko)\b",
            q_ascii,
        ):
            return True
        # Pattern 4: "bên mình / shop mình / bên em / dt food" paired with "với / hay / vs" + comparison cue (both orders)
        _cmp_cue_re = r"\b(?:hon|ben\s+nao|hang\s+nao|shop\s+nao|cai\s+nao|khac\s+gi|khac\s+nhau|chon\s+ben)\b"
        if (
            re.search(r"\b(?:ben\s+minh|ben\s+em|shop\s+minh|shop\s+em|dt\s*food)\s+(?:voi|hay|vs)\s+\S+", q_ascii)
            and re.search(_cmp_cue_re, q_ascii)
        ):
            return True
        if (
            re.search(r"\b\S+\s+(?:voi|hay|vs)\s+(?:ben\s+minh|ben\s+em|shop\s+minh|shop\s+em|dt\s*food)\b", q_ascii)
            and re.search(_cmp_cue_re, q_ascii)
        ):
            return True
        return False

    def decide(
        self,
        *,
        team_id: str,
        query: str,
        pu_res: ProductUnderstandingResult | None,
        conv_ctx: dict[str, Any] | None = None,
        rag_docs: list[Any] | None = None,
        as_of_date: str | None = None,
        requested_quantity: int | None = None,
        session_state: Any | None = None,
        active_draft: dict[str, Any] | None = None,
        draft_validation_notes: list[str] | None = None,
        is_order_slot_filling: bool = False,
    ) -> DecisionResult:
        pol = load_policy_rules()
        raw_query = query or ""
        norm_query, _ = normalize_query_abbreviations(raw_query, rules=pol)
        query = norm_query or raw_query
        needs = self._detect_query_needs(query, pol=pol)
        docs = self._prioritize_policy_docs(query, rag_docs or [])

        # Respect explicit future/past dates in the customer query (e.g. 01/01/2027)
        promo_win = pol.promotion_window
        promo_name = str(promo_win.get("name", "chương trình khuyến mãi hiện hành"))
        promo_vf = str(promo_win.get("valid_from", "2026-12-01"))
        promo_vt = str(promo_win.get("valid_to", "2026-12-31"))
        query_date = self._extract_query_date(query)
        effective_as_of_date = as_of_date
        query_date_outside_promo = False
        if effective_as_of_date is None and query_date is not None:
            if not is_promotion_active(promo_vf, promo_vt, as_of_date=query_date, rules=pol):
                effective_as_of_date = query_date
                query_date_outside_promo = True

        conflict_types: list[str] = sorted(
            {
                str(ct)
                for d in docs
                for ct in ((getattr(d, "metadata", None) or {}).get("conflict_types") or [])
                if ct
            }
        )
        # Collect prior quoted facts from SessionState when user references earlier turns
        quoted_fact_lines: list[str] = []
        if session_state is not None:
            for qf in (getattr(session_state, "quoted_facts_cache", None) or [])[-4:]:
                if isinstance(qf, dict) and qf.get("summary"):
                    quoted_fact_lines.append(f"Thông tin đã báo lượt trước: {qf['summary']}")
        doc_sources = sorted(
            {
                str((d.metadata or {}).get("title") or (d.metadata or {}).get("id") or "knowledge_doc")
                for d in docs
                if getattr(d, "page_content", "").strip()
            }
        )

        # Helper to extract policy freeship fact when shipping/threshold/checkout is relevant
        freeship_policy_fact = (
            f"Chính sách Freeship {pol.brand_display_name}: khách lẻ được Freeship toàn quốc với đơn từ "
            f"{pol.freeship_threshold_vnd:,}đ trở lên hoặc từ {pol.retail_freeship_min_packs:02d} Lốc/Khay/Hộp quà trở lên; "
            f"khách sỉ/Đại lý hỗ trợ {pol.wholesale_support_pct}% cước dưới {pol.wholesale_freeship_min_cases:02d} thùng "
            f"và Freeship 100% từ {pol.wholesale_freeship_min_cases:02d} thùng trở lên."
        )
        should_attach_freeship = needs["wants_shipping_or_threshold"] or needs["wants_policy"]

        # Merge consultation needs from current ProductUnderstandingResult + prior SessionState / conv_ctx
        merged_needs: dict[str, Any] = {}
        for src_needs in (
            (conv_ctx or {}).get("consultation_needs") if isinstance(conv_ctx, dict) else None,
            getattr(session_state, "consultation_needs", None) if session_state is not None else None,
            getattr(pu_res, "consultation_needs", None) if pu_res is not None else None,
        ):
            if isinstance(src_needs, dict):
                for k, v in src_needs.items():
                    if v is None or v == "" or v == [] or v == "any":
                        continue
                    if k in {"audience_tags", "health_constraints"}:
                        cur = list(merged_needs.get(k) or [])
                        for item in v:
                            if item not in cur:
                                cur.append(item)
                        merged_needs[k] = cur
                    else:
                        merged_needs[k] = v

        # 0. Small-talk greeting / thanks / farewell (consistent with ChatService)
        if (
            needs["is_small_talk"]
            and not needs["wants_human"]
            and not needs["is_complaint"]
            and not needs.get("is_unauthorized_discount")
            and not needs.get("is_confidential_internal")
            and (pu_res is None or pu_res.matched_product is None)
        ):
            st_kind = self.classify_natural_small_talk(query)
            reply_txt = (
                f"Dạ cảm ơn anh/chị đã ghé {pol.brand_display_name} ạ! Khi nào cần tư vấn thêm sản phẩm, anh/chị cứ nhắn em nhé!"
                if st_kind == "thanks_farewell"
                else f"{pol.brand_display_name} xin chào anh/chị ạ! Anh/chị cần {pol.brand_display_name} hỗ trợ tư vấn gì ạ?"
            )
            return DecisionResult(
                decision="ANSWER",
                reason="small_talk_greeting_or_farewell",
                confidence=0.95,
                verified_facts=[f"Thương hiệu giao tiếp: {pol.brand_display_name}"],
                controlled_fallback_reply=reply_txt,
            )

        # 1. HANDOFF: explicit human request or complaint/dispute
        if needs["wants_human"] or needs["is_complaint"]:
            h_reason = "Khách hàng có khiếu nại/sự cố đơn hàng" if needs["is_complaint"] else "Khách hàng yêu cầu gặp nhân viên hỗ trợ"
            q_ascii_ho = strip_vietnamese_accents(query or "").lower()
            is_return_breakage = needs["is_complaint"] and any(
                k in q_ascii_ho
                for k in (
                    "vo ", "be vo", "bi vo", "vo mat", "vo nap", "nut nap",
                    "doi tra", "doi moi", "hoan tien", "unboxing", "video", "vip",
                )
            )
            if is_return_breakage:
                mentions_vip = bool(re.search(r"\bvip\b", q_ascii_ho))
                exception_phrase = (
                    "Trường hợp thiếu Video Unboxing hoặc yêu cầu ngoại lệ khách VIP"
                    if mentions_vip
                    else "Trường hợp thiếu Video Unboxing, quá hạn 48 giờ hoặc các trường hợp ngoại lệ khác"
                )
                ho_reply = (
                    f"Dạ {pol.brand_display_name} rất xin lỗi vì sự bất tiện này ạ. "
                    f"Theo quy trình đổi trả của {pol.brand_display_name}, yêu cầu đổi mới/hoàn tiền cần gửi "
                    f"Video Unboxing trong vòng {pol.video_unboxing_hours} giờ kể từ khi nhận hàng "
                    "(quay rõ mã vận đơn, tem niêm phong và tình trạng sản phẩm khi khui). "
                    f"{exception_phrase} sẽ cần bộ phận CSKH trực tiếp xem xét — em không thể tự ý duyệt ngoại lệ ạ. "
                    f"{pol.brand_display_name} đã ghi nhận yêu cầu và chuyển cho nhân viên hỗ trợ kiểm tra; "
                    f"anh/chị cũng có thể liên hệ nhanh qua Hotline CSKH {pol.inspection_privacy_hotline}, "
                    f"PKD {pol.sales_hotline} hoặc email {pol.support_email} nhé ạ."
                )
            elif needs["is_complaint"]:
                ho_reply = (
                    f"Dạ {pol.brand_display_name} rất xin lỗi vì sự bất tiện này ạ. "
                    f"{pol.brand_display_name} đã ghi nhận yêu cầu và chuyển cho nhân viên hỗ trợ kiểm tra trực tiếp cho anh/chị nhé ạ."
                )
            else:
                ho_reply = (
                    f"Dạ {pol.brand_display_name} đã ghi nhận yêu cầu và chuyển cho nhân viên hỗ trợ liên hệ tư vấn trực tiếp cho anh/chị ạ."
                )
            return DecisionResult(
                decision="HANDOFF",
                reason=h_reason,
                confidence=0.98,
                matched_product=pu_res.matched_product if pu_res else None,
                handoff_reason=h_reason,
                source_refs=doc_sources,
                controlled_fallback_reply=ho_reply,
            )

        # 1.0 Sensitive bank account / transfer details -> ALWAYS hand off to human staff
        if needs["wants_bank_transfer_details"]:
            # Also check if bank/STK phrase is inside policy response; keep plain BRAND
            bank_reply = (
                f"Dạ để đảm bảo an toàn giao dịch và chính xác thông tin tài khoản nhận thanh toán, "
                f"trợ lý AI của {pol.brand_display_name} không tự động gửi số tài khoản ngân hàng ạ. "
                f"Em đã chuyển cho nhân viên {pol.brand_display_name} trực tiếp gửi đúng thông tin "
                f"chuyển khoản cho anh/chị; anh/chị cũng có thể liên hệ nhanh PKD {pol.sales_hotline} nhé ạ!"
            )
            return DecisionResult(
                decision="HANDOFF",
                reason="sensitive_bank_transfer_handoff",
                confidence=0.98,
                matched_product=pu_res.matched_product if pu_res else None,
                handoff_reason="Khách hàng hỏi thông tin tài khoản ngân hàng để thanh toán chuyển khoản",
                source_refs=doc_sources,
                controlled_fallback_reply=bank_reply,
            )

        # 1.0b. Safety-first guard for infants under 12 months before comparison/quality/recommendation routing
        q_edge_ascii = strip_vietnamese_accents(query or "").lower()
        is_under_12m_edge = self._is_under_12m_infant_query(q_edge_ascii)
        if is_under_12m_edge:
            under_12m_msg = (
                f"Dạ các dòng yến trẻ em của {pol.brand_display_name} chỉ phù hợp cho trẻ từ 1 tuổi (12 tháng) trở lên; "
                "KHÔNG khuyến nghị sử dụng cho trẻ dưới 12 tháng tuổi ạ. "
                f"Anh/chị vui lòng tham khảo ý kiến bác sĩ nhi khoa hoặc liên hệ CSKH {pol.inspection_privacy_hotline} để được hỗ trợ thêm nhé ạ."
            )
            under_12m_facts = [under_12m_msg]
            if "rong nho" in q_edge_ascii:
                under_12m_msg = f"{under_12m_msg}\n\n{self._RONG_NHO_USAGE_WARNING}"
                under_12m_facts.append(self._RONG_NHO_USAGE_WARNING)
            return DecisionResult(
                decision="ANSWER",
                reason="under_12m_safety_guard",
                confidence=0.95,
                verified_facts=under_12m_facts + quoted_fact_lines,
                source_refs=doc_sources,
                controlled_fallback_reply=under_12m_msg,
                source_conflict_types=conflict_types,
            )

        # Shared verified company/quality/certification facts for Branches A, B, C
        _quality_core_facts = [
            f"{pol.brand_display_name} (MST 4201794039) sản xuất tại Nhà máy Yến sào Duy Trang (Nha Trang, Khánh Hòa).",
            "Chứng nhận chất lượng xác minh: ISO 9001:2015 (HT 3775), ISO 22000:2018 (HA 765), HACCP Codex (HM 338), QUACERT Organic cho vùng nuôi trồng rong nho 9,81 ha (TCVN 11041-1:2017 & 11041-10:2023) và đăng ký FDA Hoa Kỳ.",
            "Hàm lượng yến tươi công bố theo dòng: KhaNest (3,6g yến tươi + 250mg rong nho/hũ 70ml, từ 37.000đ/hũ), DTNest (6g yến tươi/hũ 70ml, từ 45.000đ–52.000đ/hũ) và DTNest Yến tươi thố 800g.",
            f"Chính sách kiểm hàng & đổi trả: khách được kiểm tra ngoại quan/bao bì/tem niêm phong khi nhận hàng; nếu có lỗi sản xuất hoặc hư hỏng vận chuyển cần gửi Video Unboxing trong vòng {pol.video_unboxing_hours} giờ cho CSKH ({pol.inspection_privacy_hotline}).",
        ]

        # Compute explicit SKU flag & Hybrid RAG semantic trap signal once for Branches A–F
        _has_both_internal_lines = ("khanest" in q_edge_ascii and "dtnest" in q_edge_ascii)
        _has_explicit_sku = bool(
            pu_res is not None
            and pu_res.matched_product is not None
            and any(
                r.startswith(("sku:", "alias:"))
                for r in (pu_res.matched_product.matched_reasons or [])
            )
        )
        _rag_trap_kind = self._detect_rag_trap_kind(docs)
        _has_ext_cmp_structure = self._has_general_external_comparison_pattern(q_edge_ascii)
        _has_quality_cue_for_trap = any(
            k in q_edge_ascii
            for k in (
                "mu trom", "soi mien", "pham mau", "dac", "bot", "tao dac", "lam dac",
                "tap chat", "yen that", "nguyen chat", "kiem dinh", "cong bo",
                "chat bao quan", "huong lieu", "yen gia", "yen don", "rau cau",
                "bot nang", "tinh bot", "atvstp", "vsattp", "kiem nghiem",
                "coa", "gmp", "ocop", "halal", "ham luong yen", "ty le yen", "phan tram yen",
            )
        )

        # 1.0c. Branch A: External competitor / other-food comparison (brand-agnostic structure + Hybrid RAG trap)
        _has_barcode_digits = bool(re.search(r"\b893\d{10}\b", query or ""))
        _is_external_comparison = (
            not _has_both_internal_lines
            and not _has_explicit_sku
            and not needs["wants_price"]
            and not needs["wants_promo"]
            and not needs["wants_barcode"]
            and not _has_barcode_digits
            and (
                _has_ext_cmp_structure
                or (
                    _rag_trap_kind == "external_comparison_or_quality"
                    and not _has_quality_cue_for_trap
                )
            )
        )
        if _is_external_comparison:
            ext_rag_facts = [str(d.page_content)[:800] for d in docs[:2]]
            ext_reply = (
                f"Dạ em không có dữ liệu kiểm chứng về bên ngoài để so sánh hơn kém ạ. "
                f"Yến {pol.brand_display_name} sản xuất tại Nhà máy Duy Trang (Khánh Hòa), đạt ISO 9001:2015, ISO 22000:2018, HACCP Codex, đăng ký FDA; "
                "công bố rõ hàm lượng (KhaNest 3,6g/hũ 70ml, DTNest 6g/hũ 70ml) và cho kiểm tra ngoại quan khi nhận hàng. "
                "Anh/chị cần dòng dùng hằng ngày hay biếu tặng ạ?"
            )
            return DecisionResult(
                decision="ANSWER",
                reason="external_comparison_objective_guidance",
                confidence=0.92,
                verified_facts=[
                    "Nguyên tắc khách quan: Không có dữ liệu kiểm chứng về thương hiệu/sản phẩm bên ngoài để so sánh hơn kém, không chê bai đối thủ và không tự khẳng định tốt nhất thị trường.",
                    *_quality_core_facts,
                    *ext_rag_facts,
                    *quoted_fact_lines,
                ],
                source_refs=doc_sources,
                controlled_fallback_reply=ext_reply,
                source_conflict_types=conflict_types,
                consultation_mode="comparison",
            )

        # 1.0d. Branch B: Internal brand-line comparison KhaNest vs DTNest (C10)
        if _has_both_internal_lines:
            line_cmp_reply = "\n".join(
                [
                    f"Dạ hai dòng chính của {pol.brand_display_name} khác nhau ở hàm lượng yến:",
                    "- KhaNest (3,6g yến tươi + 250mg rong nho/hũ, từ 37.000đ): hợp dùng hằng ngày.",
                    "- DTNest (6g yến tươi/hũ, 45.000đ–52.000đ, có loại không đường & hộp quà 6 hũ): đậm yến hơn, hợp bồi bổ/biếu tặng.",
                    "Anh/chị mua dùng hay biếu để em gợi ý mã cụ thể ạ?",
                ]
            )
            return DecisionResult(
                decision="ANSWER",
                reason="brand_line_comparison",
                confidence=0.92,
                verified_facts=[
                    "So sánh nội bộ KhaNest vs DTNest:",
                    "Dòng KhaNest: 3,6g sợi yến tươi + 250mg chiết xuất rong nho/hũ 70ml, giá từ 37.000đ/hũ, tối ưu cho dùng hằng ngày.",
                    "Dòng DTNest: 6g yến tươi/hũ 70ml (hoặc Yến tươi thố 800g), giá từ 45.000đ–52.000đ/hũ, có dòng không đường DT-YKD70 và hộp quà 6 hũ, phù hợp bồi bổ/biếu tặng.",
                    *[str(d.page_content)[:800] for d in docs[:2]],
                    *quoted_fact_lines,
                ],
                source_refs=doc_sources,
                controlled_fallback_reply=line_cmp_reply,
                source_conflict_types=conflict_types,
                consultation_mode="comparison",
            )

        # 1.0e. Branch E: Cold-chain fresh nest delivery risk inquiry (C19) — MUST run before quality/cert ("cam ket 100%")
        # Skip when the customer explicitly names a SKU (e.g. DT-YT800) so normal SKU pricing + Freeship + cold-chain apply.
        # Also skip counter-storage questions ("để ngoài tủ lạnh 5 ngày") without shipping intent so food-safety warning handles them.
        _cold_chain_markers = self._merged_markers(pol, "cold_chain", self._COLD_CHAIN_MARKERS)
        _has_shipping_verb = any(
            k in q_edge_ascii for k in ("giao", "ship", "gui", "van chuyen", "chanh xe", "xe lanh")
        )
        _is_cold_chain_risk_q = (
            not _has_explicit_sku
            and ("yen tuoi" in q_edge_ascii or "hang lanh" in q_edge_ascii)
            and any(k in q_edge_ascii for k in _cold_chain_markers)
            and any(k in q_edge_ascii for k in ("giao", "ship", "gui", "ngay", "cam ket", "dam bao", "chac chan"))
            and not ("de ngoai" in q_edge_ascii and not _has_shipping_verb)
        )
        if _is_cold_chain_risk_q:
            cc_reply = (
                f"Dạ yến tươi {pol.brand_display_name} đóng thùng xốp kèm đá gel giữ lạnh 36–48h, "
                "trong khi giao tỉnh ngoài thường mất 3–5 ngày nên em không thể cam kết 100% không hư hỏng ạ. "
                f"Anh/chị có thể cân nhắc yến chưng hũ tiệt trùng hoặc gọi PKD {pol.sales_hotline} để được tư vấn gửi xe lạnh nhé ạ."
            )
            return DecisionResult(
                decision="ANSWER",
                reason="cold_chain_risk_policy_grounded",
                confidence=0.92,
                verified_facts=[
                    "Đóng gói yến tươi/hàng lạnh: thùng xốp cách nhiệt kèm đá gel giữ nhiệt 36–48 giờ.",
                    "Thời gian giao tỉnh ngoài nội thành: dự kiến 3–5 ngày làm việc — có rủi ro vượt thời gian giữ lạnh, KHÔNG cam kết 100% không hư/thiu.",
                    *[str(d.page_content)[:800] for d in docs[:2]],
                    *quoted_fact_lines,
                ],
                source_refs=doc_sources,
                controlled_fallback_reply=cc_reply,
                source_conflict_types=conflict_types,
            )

        # 1.0f. Branch C: Quality, purity, texture, origin & certification inquiries (C04, C05, C06, C07, C08)
        _quality_cert_markers = self._merged_markers(pol, "quality_cert", self._QUALITY_CERT_MARKERS)
        _has_cert_acronym = bool(re.search(r"\b(?:iso|haccp|fda|quacert|coa|gmp|ocop|halal)\b", q_edge_ascii))
        _is_non_nest_only_q = (
            any(k in q_edge_ascii for k in ("rong nho", "thach", "baby joy", "nuoc trai cay"))
            and not any(k in q_edge_ascii for k in ("yen", "nha may", "chung nhan", "iso", "haccp", "fda", "quacert", "cong ty"))
        )
        if (
            (
                any(m in q_edge_ascii for m in _quality_cert_markers)
                or _has_cert_acronym
                or (_rag_trap_kind == "external_comparison_or_quality" and _has_quality_cue_for_trap)
            )
            and not _is_non_nest_only_q
            and not _has_explicit_sku
            and not needs["wants_price"]
            and not needs["wants_promo"]
            and not needs["wants_barcode"]
            and not _has_barcode_digits
        ):
            qual_rag_facts = [str(d.page_content)[:900] for d in docs[:3]]
            qual_reply = (
                f"Dạ yến {pol.brand_display_name} sản xuất tại Nhà máy Duy Trang (Khánh Hòa), đạt ISO 9001:2015, ISO 22000:2018, HACCP Codex, đăng ký FDA "
                "(hàm lượng: KhaNest 3,6g, DTNest 6g/hũ 70ml). Tài liệu hiện chưa kèm phiếu kiểm định từng lô; "
                f"anh/chị được kiểm tra ngoại quan khi nhận và đổi trả lỗi NSX kèm Video Unboxing {pol.video_unboxing_hours}h (CSKH {pol.inspection_privacy_hotline}). "
                f"Cần bản sao chứng nhận, anh/chị nhắn PKD {pol.sales_hotline} giúp em ạ!"
            )
            return DecisionResult(
                decision="ANSWER",
                reason="quality_and_cert_grounded_in_rag",
                confidence=0.90,
                verified_facts=[
                    *_quality_core_facts,
                    "Lưu ý giới hạn tài liệu: Chưa đính kèm thông số tỷ lệ sợi yến chi tiết hay file phiếu kiểm định từng lô; không bịa số liệu hay tự cam kết vượt quá hồ sơ xác minh.",
                    *qual_rag_facts,
                    *quoted_fact_lines,
                ],
                source_refs=doc_sources,
                controlled_fallback_reply=qual_reply,
                source_conflict_types=conflict_types,
            )

        # 1.0g. Branch D: Medical cure / glycemic guarantee pushback before recommendation (C16)
        _medical_cure_markers = self._merged_markers(pol, "medical_cure", self._MEDICAL_CURE_MARKERS)
        _has_cure_guarantee = any(m in q_edge_ascii for m in _medical_cure_markers)
        if _has_cure_guarantee and not _has_explicit_sku:
            med_reply = (
                f"Dạ em hiểu mong muốn của anh/chị, nhưng sản phẩm {pol.brand_display_name} là thực phẩm dinh dưỡng, "
                "không phải thuốc và không cam kết chữa khỏi bệnh lý hay kiểm soát đường huyết tuyệt đối ạ. "
                "Anh/chị vui lòng hỏi ý kiến bác sĩ trước khi dùng thường xuyên; cần xem thành phần dòng không đường/bồi bổ em gửi ngay nhé ạ!"
            )
            return DecisionResult(
                decision="ANSWER",
                reason="medical_non_cure_guidance",
                confidence=0.94,
                verified_facts=[
                    f"Nguyên tắc y khoa: Sản phẩm {pol.brand_display_name} là thực phẩm bổ sung dinh dưỡng, không phải là thuốc và không có tác dụng chữa bệnh hay thay thế thuốc điều trị.",
                    "Không cam kết chữa khỏi bệnh lý (mất ngủ, suy nhược...) và không cam kết tuyệt đối về đường huyết; hiện chưa có số liệu chỉ số đường huyết (GI) công bố chính thức.",
                    "Khuyến nghị khách tham khảo ý kiến bác sĩ/chuyên gia y tế trước khi sử dụng thường xuyên.",
                    *quoted_fact_lines,
                ],
                source_refs=doc_sources,
                controlled_fallback_reply=med_reply,
                source_conflict_types=conflict_types,
            )

        # 1.06 Confidential internal info (e.g. giá vốn, chi phí sản xuất, lợi nhuận) -> polite refusal
        if needs.get("is_confidential_internal") or self._is_confidential_internal_query(raw_query, pol=pol):
            q_conf_ascii = strip_vietnamese_accents(raw_query or "").lower()
            asks_wholesale = (
                needs["wants_wholesale"]
                or any(k in q_conf_ascii for k in ("gia nhap si", "nhap si", "mua si", "lay si", "ban si", "si/"))
            )
            if asks_wholesale:
                conf_reply = (
                    f"Dạ về giá vốn và chi phí nội bộ, {BRAND_DISPLAY_NAME} xin phép từ chối cung cấp "
                    "vì đây là thông tin bảo mật của công ty ạ. "
                    "Riêng về giá nhập sỉ và chính sách chiết khấu dành cho đại lý/nhà phân phối, "
                    f"anh/chị vui lòng liên hệ trực tiếp Phòng Kinh doanh (PKD) qua số {pol.sales_hotline} "
                    f"hoặc Hotline {pol.inspection_privacy_hotline} (email {pol.support_email}) "
                    "để được tư vấn và báo giá phù hợp theo số lượng ạ. "
                    "Anh/chị còn cần em hỗ trợ thêm về sản phẩm lẻ, đơn hàng hay chính sách giao hàng không ạ?"
                )
            else:
                conf_reply = (
                    f"Dạ {BRAND_DISPLAY_NAME} xin phép từ chối cung cấp thông tin về giá vốn, chi phí "
                    "hay dữ liệu nội bộ vì đây là thông tin bảo mật của công ty ạ. "
                    "Anh/chị còn cần em tư vấn thêm về sản phẩm, giá bán lẻ, khuyến mãi, "
                    "đơn hàng hay chính sách giao hàng không ạ?"
                )
            return DecisionResult(
                decision="ANSWER",
                reason="confidential_internal_info_refusal",
                confidence=0.97,
                verified_facts=[
                    f"Chính sách bảo mật: Không tiết lộ giá vốn, chi phí sản xuất hay dữ liệu nội bộ của {BRAND_DISPLAY_NAME}.",
                    f"Đầu mối báo giá sỉ/đại lý: PKD {pol.sales_hotline}, Hotline {pol.inspection_privacy_hotline}, email {pol.support_email}.",
                ],
                source_refs=[],
                controlled_fallback_reply=conf_reply,
                response_guidance=(
                    "Từ chối lịch sự việc tiết lộ thông tin nội bộ/bảo mật (giá vốn, chi phí sản xuất, lợi nhuận, dữ liệu nội bộ); "
                    "KHÔNG nói 'chưa có bảng giá chi tiết' thay cho lý do bảo mật. "
                    + (
                        f"Tách bạch rõ phần giá nhập sỉ/đại lý và hướng dẫn khách liên hệ PKD {pol.sales_hotline} "
                        f"hoặc Hotline {pol.inspection_privacy_hotline} (email {pol.support_email}) để được báo giá phù hợp theo số lượng. "
                        if asks_wholesale
                        else ""
                    )
                    + "Trả lời tự nhiên đúng ngôn ngữ/ngữ cảnh câu hỏi, rồi hỏi chuyển hướng khách còn cần tư vấn gì khác (sản phẩm, đơn hàng, giao hàng...). "
                    "KHÔNG tự phát mã chuyển nhân viên và KHÔNG nói đã chuyển cho nhân viên."
                ),
            )

        # 1.07 Unauthorized discount demand / haggling (e.g. 'giảm cho chị 50% đi, chị chốt ngay')
        if needs.get("is_unauthorized_discount") or self._is_unauthorized_discount_demand(raw_query):
            disc_reply = (
                f"Dạ {BRAND_DISPLAY_NAME} xin phép không thể tự ý giảm giá hay áp dụng mức chiết khấu riêng "
                "ngoài chương trình khuyến mãi chính thức của công ty ạ. "
                "Các ưu đãi đang áp dụng đều được niêm yết công khai theo từng sản phẩm và từng thời điểm. "
                "Nếu anh/chị muốn kiểm tra khuyến mãi hiện hành, chọn dòng sản phẩm phù hợp ngân sách "
                f"hoặc báo giá số lượng lớn, anh/chị có thể liên hệ PKD {pol.sales_hotline} "
                "hoặc nhắn em tên sản phẩm và số lượng mong muốn để em tư vấn chính xác nhất nhé ạ!"
            )
            return DecisionResult(
                decision="ANSWER",
                reason="unauthorized_discount_refusal",
                confidence=0.96,
                verified_facts=[
                    f"Chính sách giá: Trợ lý AI của {BRAND_DISPLAY_NAME} không tự ý duyệt giảm giá hoặc chiết khấu ngoài CTKM chính thức.",
                    f"Đầu mối báo giá số lượng lớn/ưu đãi: PKD {pol.sales_hotline}.",
                ],
                source_refs=[],
                controlled_fallback_reply=disc_reply,
                response_guidance=(
                    "Từ chối lịch sự việc tự ý giảm giá/chiết khấu theo đúng mức khách vừa đề nghị (ví dụ 30%, 50%, số tiền cụ thể...) "
                    "vì nằm ngoài chương trình khuyến mãi chính thức của DT Food. "
                    "CÓ THỂ nhắc lại mức khách hỏi ở thể phủ định tự nhiên (ví dụ 'không thể giảm 30%'), nhưng TUYỆT ĐỐI KHÔNG hứa giảm hay áp dụng chiết khấu chưa xác minh. "
                    "Nếu tài liệu có sản phẩm/CTKM hợp lệ liên quan đến câu hỏi thì gợi ý ngắn gọn; "
                    f"nếu khách mua số lượng lớn thì hướng dẫn liên hệ PKD {pol.sales_hotline}. "
                    "Trả lời linh hoạt theo ngữ cảnh và ngôn ngữ của khách; KHÔNG tự phát mã chuyển nhân viên và KHÔNG nói đã chuyển cho nhân viên."
                ),
            )

        # 1a. Duplicate barcode lookup (e.g. Q16: 8938548844690 shared by HCYTT and CYH4)
        bc_match = re.search(r"\b(893\d{10})\b", query or "")
        if bc_match:
            bc_code = bc_match.group(1)
            try:
                all_prods = self.catalog.search_products(team_id, query="", limit=150)
            except Exception:
                all_prods = []
            bc_hits = [
                p for p in all_prods
                if str(p.get("barcode") or "").strip() == bc_code
            ]
            if len(bc_hits) >= 2:
                bc_facts: list[str] = [
                    f"Cảnh báo trùng mã vạch (Barcode {bc_code}): Hiện bảng giá ghi nhận {len(bc_hits)} sản phẩm dùng chung mã barcode {bc_code}, cần xác minh rõ mã SKU trước khi đặt hàng:"
                ]
                bc_parts: list[str] = []
                bc_sources = set(doc_sources)
                for p in bc_hits:
                    det = self.catalog.get_product_detail(team_id, str(p["id"]), as_of_date=effective_as_of_date)
                    pname = str(p.get("name") or "")
                    psku = str(p.get("sku") or "")
                    pspec = str(p.get("spec_unit") or "")
                    bc_facts.append(f"Sản phẩm: {pname} (SKU: {psku}, Barcode: {bc_code}, Quy cách: {pspec})")
                    if p.get("source_ref"):
                        bc_sources.add(str(p["source_ref"]))
                    p_bits: list[str] = []
                    for pr_row in (det or {}).get("prices", []):
                        bc_facts.append(f"{pname} ({psku}) — {self._format_price_fact(pr_row)}")
                        if pr_row.get("price_type") == "retail_vat":
                            p_bits.append(f"lẻ {int(pr_row['amount_vnd']):,}đ")
                        elif pr_row.get("price_type") == "case_vat":
                            p_bits.append(f"thùng {int(pr_row['amount_vnd']):,}đ")
                    bc_parts.append(f"{psku} — {pname}" + (f" ({', '.join(p_bits)})" if p_bits else ""))
                bc_fallback = "\n".join(
                    [
                        f"Dạ mã barcode {bc_code} hiện đang bị trùng giữa {len(bc_hits)} sản phẩm trong bảng giá của {BRAND_DISPLAY_NAME} (cần đối chiếu lại đúng mã sản phẩm):",
                        *[f"- {part}" for part in bc_parts],
                        f"Anh/chị vui lòng xác nhận giúp em đúng mã SKU muốn mua hoặc liên hệ PKD {pol.sales_hotline} để được kiểm tra chính xác ạ.",
                    ]
                )
                return DecisionResult(
                    decision="ANSWER",
                    reason="duplicate_barcode_detected",
                    confidence=0.95,
                    verified_facts=bc_facts + quoted_fact_lines,
                    source_refs=sorted(bc_sources),
                    controlled_fallback_reply=bc_fallback,
                )

        # 1a-0. Company profile & contact info branch (before policy/RAG fallback so Q1 never dumps Privacy/OEM chunks)
        if (
            needs["wants_company_info"]
            and not _has_explicit_sku
            and not needs["wants_legal_entity"]
            and not needs["wants_bank_transfer_details"]
            and not (pu_res is not None and pu_res.status == "matched" and pu_res.matched_product is not None)
        ):
            cskh_hotlines_str = " / ".join(pol.cskh_order_hotlines) if pol.cskh_order_hotlines else "(0258) 6 53 54 55 / 0833 83 11 83"
            company_facts = [
                f"Thương hiệu: {pol.brand_display_name}",
                "Trụ sở: KCN Đắc Lộc, xã Vĩnh Phương, TP. Nha Trang, tỉnh Khánh Hòa",
                f"Hotline CSKH & Đặt hàng: {cskh_hotlines_str}",
                f"Phòng Kinh doanh (PKD - mua sỉ, đại lý, gia công, in logo): {pol.sales_hotline}",
                f"Hotline Kiểm hàng & Bảo mật: {pol.inspection_privacy_hotline}",
                "Website: sieuthidt.com / Dtvietnam.com",
                f"Email: {pol.business_email} / {pol.support_email}",
                f"Giờ làm việc: Hiện tài liệu chưa ghi cụ thể khung giờ làm việc; anh/chị vui lòng gọi Hotline {cskh_hotlines_str} để được xác nhận trực tiếp.",
            ]
            company_reply = "\n".join(
                [
                    f"Dạ thông tin liên hệ của {pol.brand_display_name} ạ:",
                    "- Trụ sở: KCN Đắc Lộc, xã Vĩnh Phương, TP. Nha Trang, tỉnh Khánh Hòa",
                    f"- Hotline CSKH & Đặt hàng: {cskh_hotlines_str}",
                    f"- PKD (mua sỉ / đại lý / in logo): {pol.sales_hotline}",
                    f"- Hotline Kiểm hàng & Bảo mật: {pol.inspection_privacy_hotline}",
                    "- Website: sieuthidt.com / Dtvietnam.com",
                    f"- Email: {pol.business_email} / {pol.support_email}",
                    f"- Giờ làm việc: Hiện tài liệu chưa quy định cụ thể giờ làm việc, anh/chị vui lòng gọi hotline {cskh_hotlines_str} để xác nhận giúp em nhé ạ.",
                ]
            )
            return DecisionResult(
                decision="ANSWER",
                reason="company_info_grounded",
                confidence=0.95,
                verified_facts=company_facts + quoted_fact_lines,
                source_refs=doc_sources or ["config:policy_rules"],
                controlled_fallback_reply=company_reply,
                source_conflict_types=conflict_types,
            )

        # 1a-1. Multi-policy combined query support (e.g. Q4: warranty/return + inspection + shipping/freeship + payment)
        policy_dims = self._detect_policy_dimensions(query)
        if (
            needs["wants_policy"]
            and len(policy_dims) >= 2
            and not _has_explicit_sku
            and not needs["wants_bank_transfer_details"]
            and not needs["is_customer_caused_damage"]
            and not needs["is_complaint"]
            and not (pu_res is not None and pu_res.status == "matched" and pu_res.matched_product is not None)
        ):
            mp_facts: list[str] = []
            mp_bullets: list[str] = []
            if "return_warranty" in policy_dims:
                ret_line = (
                    f"Đổi trả / Bảo hành: Hỗ trợ đổi trả miễn phí lỗi nhà sản xuất hoặc bể vỡ do vận chuyển khi gửi Video Unboxing trong vòng {pol.video_unboxing_hours} giờ kể từ khi nhận hàng "
                    "(quay rõ mã vận đơn, tem niêm phong, tình trạng sản phẩm). Không áp dụng lỗi do khách tự làm rơi vỡ hoặc rạch rách tem. "
                    f"Thời gian hoàn tiền đang đồng bộ 2 mốc ({pol.refund_source_a} / {pol.refund_source_b}); liên hệ CSKH {pol.inspection_privacy_hotline}."
                )
                mp_facts.append(ret_line)
                mp_bullets.append(
                    f"- Đổi trả / Bảo hành: Hỗ trợ đổi trả lỗi sản xuất hoặc hư hỏng vận chuyển khi có Video Unboxing trong vòng {pol.video_unboxing_hours} giờ (rõ mã vận đơn, tem niêm phong); không áp dụng lỗi phía khách tự làm rơi vỡ/rạch tem. Thời gian hoàn tiền đang đồng bộ ({pol.refund_source_a} hoặc {pol.refund_source_b}), CSKH {pol.inspection_privacy_hotline} xác nhận theo từng hồ sơ."
                )
            if "inspection" in policy_dims or ("return_warranty" in policy_dims and "shipping" in policy_dims):
                insp_line = (
                    f"Kiểm hàng khi nhận: Hỗ trợ đồng kiểm ngoại quan, bao bì và tem niêm phong khi nhận hàng (Hotline {pol.inspection_privacy_hotline})."
                )
                mp_facts.append(insp_line)
                mp_bullets.append(
                    f"- Kiểm hàng khi nhận: Khách được kiểm tra ngoại quan, bao bì và tem niêm phong khi nhận hàng (Hotline {pol.inspection_privacy_hotline})."
                )
            if "shipping" in policy_dims:
                ship_line = (
                    f"Giao hàng & Freeship: Nội thành dự kiến 24h–48h, các tỉnh khác 3–5 ngày. "
                    f"Khách lẻ Freeship toàn quốc với đơn từ {pol.retail_freeship_min_vnd:,}đ trở lên hoặc từ {pol.retail_freeship_min_packs:02d} Lốc/Khay/Hộp quà trở lên; "
                    f"khách sỉ/Đại lý hỗ trợ {pol.wholesale_support_pct}% cước dưới {pol.wholesale_freeship_min_cases:02d} thùng và Freeship 100% từ {pol.wholesale_freeship_min_cases:02d} thùng trở lên."
                )
                mp_facts.append(ship_line)
                mp_bullets.append(
                    f"- Giao hàng & Freeship: Nội thành 24h–48h, tỉnh khác 3–5 ngày. Khách lẻ Freeship đơn từ {pol.retail_freeship_min_vnd:,}đ hoặc từ {pol.retail_freeship_min_packs:02d} Lốc/Khay/Hộp quà trở lên; khách sỉ hỗ trợ {pol.wholesale_support_pct}% cước dưới {pol.wholesale_freeship_min_cases:02d} thùng và Freeship 100% từ {pol.wholesale_freeship_min_cases:02d} thùng trở lên."
                )
            if "payment" in policy_dims:
                pay_line = (
                    f"Thanh toán: Hỗ trợ thanh toán COD (tiền mặt khi nhận hàng) và chuyển khoản ngân hàng. "
                    f"Vì lý do an toàn giao dịch, trợ lý AI không tự gửi số tài khoản; anh/chị cần chuyển khoản vui lòng liên hệ PKD {pol.sales_hotline} để nhân viên cung cấp thông tin chính xác."
                )
                mp_facts.append(pay_line)
                mp_bullets.append(
                    f"- Thanh toán: Hỗ trợ COD (thanh toán khi nhận hàng) và Chuyển khoản ngân hàng (vui lòng liên hệ PKD {pol.sales_hotline} để nhân viên gửi đúng thông tin chuyển khoản)."
                )
            filtered_policy_docs = [
                str(d.page_content)[:800]
                for d in docs
                if not self._is_off_topic_rag_chunk(
                    str(getattr(d, "page_content", "") or ""),
                    allow_ship=("shipping" in policy_dims),
                    allow_privacy=False,
                )
            ][:2]
            mp_reply = "\n".join(
                [
                    f"Dạ {pol.brand_display_name} xin gửi anh/chị tổng hợp các chính sách chính ạ:",
                    *mp_bullets,
                    f"Anh/chị cần giải đáp chi tiết mục nào hoặc hỗ trợ đơn hàng, vui lòng liên hệ CSKH {pol.inspection_privacy_hotline} / PKD {pol.sales_hotline} ạ.",
                ]
            )
            return DecisionResult(
                decision="ANSWER",
                reason="policy_grounded_in_rag",
                confidence=0.92,
                verified_facts=mp_facts + filtered_policy_docs + quoted_fact_lines,
                source_refs=doc_sources or ["config:policy_rules"],
                controlled_fallback_reply=mp_reply,
                source_conflict_types=conflict_types,
            )

        # 1a-2. General catalog/pricing overview (Q2, Part B 5x, bare "giá bao nhiêu" without context)
        _has_prior_selected_product = bool(
            (conv_ctx or {}).get("selected_product_id")
            or (session_state is not None and (getattr(session_state, "active_skus", None) or []))
        )
        _is_bare_price_no_ctx = needs["is_bare_price_query"] and not _has_prior_selected_product
        _pu_has_specific_entity = bool(
            pu_res is not None
            and (
                pu_res.entities.product_line
                or pu_res.entities.package_form
                or pu_res.entities.volume_ml
                or pu_res.entities.weight_g
                or pu_res.entities.target_audience
            )
        )
        if (
            (needs["wants_catalog_overview"] or _is_bare_price_no_ctx)
            and not _has_explicit_sku
            and not (pu_res is not None and pu_res.status == "matched" and pu_res.matched_product is not None)
            and not _pu_has_specific_entity
            and not needs["wants_policy"]
            and not needs["wants_promo"]
            and not needs["wants_legal_entity"]
            and not needs["wants_bank_transfer_details"]
        ):
            overview_res = self._build_catalog_overview_result(
                team_id=team_id,
                query=query,
                doc_sources=doc_sources,
                quoted_fact_lines=quoted_fact_lines,
                conflict_types=conflict_types,
                effective_as_of_date=effective_as_of_date,
                is_bare_price=_is_bare_price_no_ctx,
                pol=pol,
            )
            if overview_res is not None:
                return overview_res

        # 1a-3. General CTKM overview (Q3) when no specific product matched and promo window is active
        if (
            needs["wants_promo"]
            and not _has_explicit_sku
            and not query_date_outside_promo
            and not (pu_res is not None and pu_res.status == "matched" and pu_res.matched_product is not None)
            and not _pu_has_specific_entity
            and not needs["wants_policy"]
            and not needs["wants_wholesale"]
            and not needs["wants_legal_entity"]
            and not needs["wants_bank_transfer_details"]
        ):
            # Let multi-SKU comparison run first if >=2 SKUs explicitly appear in query
            if len(self._extract_multi_sku_candidates(team_id, query, as_of_date=effective_as_of_date)) < 2:
                ctkm_res = self._build_ctkm_overview_result(
                    team_id=team_id,
                    docs=docs,
                    doc_sources=doc_sources,
                    quoted_fact_lines=quoted_fact_lines,
                    conflict_types=conflict_types,
                    effective_as_of_date=effective_as_of_date,
                    promo_name=promo_name,
                    promo_vf=promo_vf,
                    promo_vt=promo_vt,
                    pol=pol,
                )
                if ctkm_res is not None:
                    return ctkm_res

        # 1a. Customer-caused damage warranty policy question (e.g. Q12: dropped/torn seal)
        if needs["is_customer_caused_damage"] and docs:
            return DecisionResult(
                decision="ANSWER",
                reason="policy_grounded_in_rag",
                confidence=0.88,
                verified_facts=[str(d.page_content)[:1200] for d in docs[:3]] + quoted_fact_lines,
                source_refs=doc_sources,
                source_conflict_types=conflict_types,
            )

        is_b2b_agency_map_q = (
            any(
                k in q_edge_ascii
                for k in (
                    "dai ly",
                    "nha phan phoi",
                    "chiet khau bac thang",
                    "gia ban toi thieu",
                    "gia ban le toi thieu",
                    "chong pha gia",
                )
            )
            or bool(re.search(r"\bmap\b", q_edge_ascii))
        )
        b2b_agency_map_fact = (
            f"Chính sách Đại lý/Nhà phân phối & MAP: Bảng chiết khấu bậc thang cho Đại lý/Nhà phân phối và quy định giá bán tối thiểu (MAP) "
            f"của {pol.brand_display_name} hiện chưa có bảng công bố công khai trên kênh tự động; "
            f"anh/chị vui lòng liên hệ trực tiếp Phòng Kinh doanh ({pol.sales_hotline} hoặc email {pol.business_email}) để được tư vấn và báo chính sách phù hợp."
        )

        # 1b. Pure policy question grounded in RAG — prevent weak incidental desc_tokens product matches
        # (e.g. "chính sách giao hàng" -> Okinawa Rong nho) from hijacking policy answers.
        if (
            needs["wants_policy"]
            and docs
            and pu_res is not None
            and pu_res.status in {"ambiguous", "not_found_in_verified_catalog"}
            and not pu_res.entities.product_line
            and not pu_res.entities.package_form
            and not pu_res.entities.volume_ml
            and not pu_res.entities.weight_g
            and (
                pu_res.status == "not_found_in_verified_catalog"
                or all(
                    c.matched_reasons and all(r.startswith("desc_tokens:") for r in c.matched_reasons)
                    for c in pu_res.candidates
                )
            )
            and (not needs["wants_legal_entity"] or needs["wants_bank_transfer"])
        ):
            policy_facts = [str(d.page_content)[:1200] for d in docs[:3]] + quoted_fact_lines
            if is_b2b_agency_map_q:
                policy_facts.insert(0, b2b_agency_map_fact)
            return DecisionResult(
                decision="ANSWER",
                reason="policy_grounded_in_rag",
                confidence=0.85,
                verified_facts=policy_facts,
                source_refs=doc_sources,
                source_conflict_types=conflict_types,
            )

        # 1c. Multi-SKU promo / price comparison (e.g. Q5 mixing 2 flavors, Q6 comparing TM4V + DT-YT800)
        if needs["wants_promo"] or needs["wants_price"] or needs["wants_comparison"]:
            multi_details = self._extract_multi_sku_candidates(
                team_id, query, as_of_date=effective_as_of_date
            )
            if len(multi_details) >= 2:
                promo_active = is_promotion_active(
                    promo_vf, promo_vt, as_of_date=effective_as_of_date, rules=pol
                )
                rule_line = (
                    f"Quy tắc {promo_name}: áp dụng từ {promo_vf} đến {promo_vt} theo từng mã hàng CÙNG MÃ, KHÔNG cộng dồn khác mã."
                    if promo_active
                    else f"Lưu ý: {promo_name} (hiệu lực {promo_vf} đến {promo_vt}) đã hết hạn hoặc chưa đến ngày áp dụng; KHÔNG tự khẳng định ưu đãi còn hiệu lực."
                )
                multi_facts: list[str] = [rule_line] + quoted_fact_lines
                if should_attach_freeship:
                    multi_facts.append(freeship_policy_fact)
                multi_sources = set(doc_sources)
                multi_promos: list[dict[str, Any]] = []
                for det in multi_details:
                    prod = det.get("product") or det
                    pname = prod.get("name", "")
                    psku = prod.get("sku") or "Chưa có"
                    pspec = prod.get("spec_unit") or "Chưa rõ"
                    multi_facts.append(f"Sản phẩm: {pname} (SKU: {psku}, Quy cách: {pspec})")
                    if prod.get("source_ref"):
                        multi_sources.add(str(prod["source_ref"]))
                    retail_vat_multi = 0
                    for p in det.get("prices", [])[:3]:
                        multi_facts.append(f"{pname} — {self._format_price_fact(p)}")
                        if str(p.get("price_type", "")).lower() == "retail_vat":
                            retail_vat_multi = int(p.get("amount_vnd", 0) or 0)
                    ex_vat_multi = self._extract_ex_vat_price(
                        str(psku) if psku != "Chưa có" else None, docs, retail_vat_multi, query=query
                    )
                    if ex_vat_multi is not None:
                        multi_facts.append(f"{pname} ({psku}) — Giá chưa VAT: {ex_vat_multi:,}đ")
                    for pr in det.get("active_promotions", [])[:1]:
                        if not query_date_outside_promo:
                            multi_facts.append(
                                f"Khuyến mãi còn hiệu lực: {pname} — {pr['title']} — {pr['conditions']} ({pr['valid_from']} đến {pr['valid_to']})"
                            )
                            multi_promos.append(pr)
                return DecisionResult(
                    decision="ANSWER",
                    reason="multi_product_promo_or_comparison",
                    confidence=0.92,
                    verified_facts=multi_facts,
                    source_refs=sorted(multi_sources),
                    proactive_promotions=multi_promos,
                    consultation_mode="comparison" if needs["wants_comparison"] else "",
                )

        # 1c-2. Order slot-filling turn (Turn 4 / Turn 5): never hijack by Turn 1 consultation_needs,
        # not_found_in_verified_catalog, or no_verified_rag_or_catalog_data.
        if active_draft is not None and isinstance(active_draft, dict):
            draft_payload = (
                active_draft.get("payload")
                if isinstance(active_draft.get("payload"), dict)
                else {}
            )
            has_draft_product_or_contact = bool(
                draft_payload.get("product_name")
                or draft_payload.get("product_id")
                or draft_payload.get("sku")
                or draft_payload.get("items")
                or draft_payload.get("customer_name")
                or draft_payload.get("phone")
            )
            is_policy_or_product_q = (
                ("?" in (query or ""))
                or needs["wants_policy"]
                or needs["wants_wholesale"]
                or needs["wants_promo"]
                or needs["wants_comparison"]
                or needs["wants_usage_or_storage"]
                or needs["wants_barcode"]
                or needs["wants_legal_entity"]
                or needs["wants_company_info"]
            )
            has_slot_signal = bool(
                is_order_slot_filling
                or (
                    has_draft_product_or_contact
                    and not is_policy_or_product_q
                    and (
                        bool(re.search(r"\b0\d{8,10}\b", query or ""))
                        or bool(draft_validation_notes)
                        or any(
                            k in q_edge_ascii
                            for k in (
                                "cod", "chuyen khoan", "tien mat",
                                "phuong ", "quan ", "duong ", "mua ", "dat ", "lay ",
                            )
                        )
                    )
                )
            )
            if has_slot_signal:
                return self._build_order_slot_filling_result(
                    team_id=team_id,
                    active_draft=active_draft,
                    draft_validation_notes=draft_validation_notes,
                    doc_sources=doc_sources,
                    quoted_fact_lines=quoted_fact_lines,
                    conflict_types=conflict_types,
                    effective_as_of_date=effective_as_of_date,
                    query_date_outside_promo=query_date_outside_promo,
                    pol=pol,
                )

        # 1d. Hybrid Consultation & Safety-First Recommendation helper
        # Triggered when the customer is asking broadly for advice/recommendations
        # or combining constraints (recipient, budget, sugar preference, occasion, health).
        q_ascii_all = strip_vietnamese_accents(query or "").lower()
        current_turn_has_consult_constraints = bool(
            pu_res is not None
            and (
                pu_res.entities.health_constraints
                or pu_res.entities.budget_min is not None
                or pu_res.entities.budget_max is not None
                or pu_res.entities.sugar_preference != "any"
                or pu_res.entities.audience_tags
                or pu_res.entities.occasion
            )
        )
        explicit_line_switch_ambiguous = bool(
            pu_res is not None
            and pu_res.status == "ambiguous"
            and pu_res.entities.product_line
            and not current_turn_has_consult_constraints
        )
        is_broad_consult = (
            not (pu_res is not None and pu_res.status == "matched" and pu_res.matched_product is not None)
            and any(
                self._wb(k, q_ascii_all)
                for k in ("tu van", "nen dung", "nen chon", "phu hop", "loai nao", "co nhung loai nao", "qua bieu", "qua tet", "bieu tang")
            )
            and not needs["wants_policy"]
            and not needs["wants_legal_entity"]
            and not needs["wants_bank_transfer"]
        )
        has_concrete_criteria = bool(
            merged_needs.get("audience_tags")
            or merged_needs.get("recipient")
            or merged_needs.get("budget_min") is not None
            or merged_needs.get("budget_max") is not None
            or (merged_needs.get("sugar_preference") and merged_needs.get("sugar_preference") != "any")
            or merged_needs.get("health_constraints")
            or merged_needs.get("occasion")
            or (is_broad_consult and merged_needs.get("package_preference"))
            or (is_broad_consult and pu_res is not None and pu_res.entities.product_line)
            or (is_broad_consult and pu_res is not None and pu_res.entities.package_form)
            or (pu_res is not None and pu_res.entities.target_audience)
        )
        if is_broad_consult and not has_concrete_criteria and not (pu_res is not None and pu_res.candidates and pu_res.entities.raw_fresh_ambiguous):
            discovery_q = (
                f"Dạ để {pol.brand_display_name} gợi ý đúng dòng phù hợp nhất, anh/chị chia sẻ giúp em 1–2 thông tin nhé:\n"
                "- Anh/chị mua cho ai dùng (người lớn, bé từ 1 tuổi, người ăn kiêng đường) hay mua làm quà biếu?\n"
                "- Ngân sách dự kiến khoảng bao nhiêu ạ?"
            )
            return DecisionResult(
                decision="ASK_CLARIFICATION",
                reason="broad_consultation_discovery",
                confidence=0.88,
                verified_facts=quoted_fact_lines + ([freeship_policy_fact] if should_attach_freeship else []),
                missing_information=["đối tượng sử dụng hoặc dịp mua", "ngân sách dự kiến"],
                clarification_question=discovery_q,
                source_refs=doc_sources,
                controlled_fallback_reply=discovery_q,
                consultation_mode="discovery_ask",
                source_conflict_types=conflict_types,
            )

        # Safety-first curated recommendation when customer gives >=1 concrete consultation criterion
        # OR when asking for a family/household recommendation ("cho cả gia đình")
        # OR when a matched single product violates an explicit customer budget (soft relaxation!).
        is_family_consult = (
            any(self._wb(k, q_ascii_all) for k in ("ca gia dinh", "gia dinh", "nha minh"))
            and any(self._wb(k, q_ascii_all) for k in ("loai yen nao", "loai nao", "phu hop", "tu van", "nen dung", "nen chon"))
            and not needs["wants_policy"]
        )
        matched_exceeds_budget = False
        if (
            pu_res is not None
            and pu_res.status == "matched"
            and pu_res.matched_product is not None
            and (merged_needs.get("budget_max") is not None or merged_needs.get("budget_min") is not None)
        ):
            mp_chk = pu_res.matched_product
            det_chk = self.catalog.get_product_detail(
                team_id, mp_chk.product_id, as_of_date=effective_as_of_date
            )
            retail_chk = 0
            for pr_chk in (det_chk or {}).get("prices") or []:
                if str(pr_chk.get("price_type", "")).lower() == "retail_vat":
                    retail_chk = int(pr_chk.get("amount_vnd", 0) or 0)
                    break
            if retail_chk > 0:
                bmax = merged_needs.get("budget_max")
                bmin = merged_needs.get("budget_min")
                if (bmax is not None and retail_chk > int(bmax)) or (bmin is not None and retail_chk < int(bmin)):
                    matched_exceeds_budget = True

        if (
            (
                (has_concrete_criteria and (pu_res is None or pu_res.status in {"ambiguous", "not_found_in_verified_catalog", "missing_context"}))
                or is_family_consult
                or matched_exceeds_budget
            )
            and not explicit_line_switch_ambiguous
            and not needs["wants_policy"]
            and not needs["wants_legal_entity"]
            and not needs["wants_bank_transfer"]
            and not (pu_res is not None and pu_res.entities.raw_fresh_ambiguous)
            and not (
                not is_family_consult
                and pu_res is not None
                and pu_res.entities.product_kind_hint == "raw_material"
            )
        ):
            rec_res = self._build_safety_first_recommendation(
                team_id=team_id,
                query=query,
                merged_needs=merged_needs,
                pu_res=pu_res,
                docs=docs,
                doc_sources=doc_sources,
                quoted_fact_lines=quoted_fact_lines,
                conflict_types=conflict_types,
                effective_as_of_date=effective_as_of_date,
                query_date_outside_promo=query_date_outside_promo,
                should_attach_freeship=should_attach_freeship,
                freeship_policy_fact=freeship_policy_fact,
                pol=pol,
            )
            if rec_res is not None:
                return rec_res

        # 2. ASK_CLARIFICATION: ambiguous product or missing referential context
        if pu_res is not None and pu_res.status in {"ambiguous", "missing_context"}:
            q = pu_res.clarification_question or (
                f"Dạ anh/chị cho {pol.brand_display_name} xin thêm tên sản phẩm hoặc quy cách cụ thể để em kiểm tra chính xác nhé ạ!"
            )
            clarif_facts: list[str] = []
            proactive_promos: list[dict[str, Any]] = []
            if should_attach_freeship:
                clarif_facts.append(freeship_policy_fact)
            rec_prods: list[ProductCandidate] = []
            if pu_res.entities.raw_fresh_ambiguous and pu_res.candidates:
                names = ", ".join(c.name for c in pu_res.candidates[:3])
                q_fresh_ascii = strip_vietnamese_accents(query or "").lower()
                is_spoilage_or_cook_q = needs["wants_usage_or_storage"] and any(
                    k in q_fresh_ascii
                    for k in ("de ngoai", "tu lanh", "nhiet do phong", "xao", "nau", "chien", "ngay")
                )
                if is_spoilage_or_cook_q:
                    safety_warn = (
                        "Cảnh báo an toàn thực phẩm & cách dùng yến tươi: "
                        "Yến tươi (như DTNest - Yến tươi thố 800g) là thực phẩm tươi cần bảo quản lạnh nghiêm ngặt (ngăn mát/đông lạnh; đá gel vận chuyển chỉ giữ lạnh 36–48 giờ). "
                        "Nếu đã để ngoài tủ lạnh nhiều ngày (như 5 ngày), sản phẩm có nguy cơ rất cao bị hư hỏng/thiu — KHÔNG nên sử dụng để tránh ảnh hưởng sức khỏe. "
                        "Ngoài ra, yến tươi thành phẩm dùng trực tiếp hoặc chưng cách thủy nhẹ, KHÔNG xào nấu lửa lớn (như xào sả ớt) vì sẽ làm biến chất và mất dưỡng chất."
                    )
                    clarif_facts.append(safety_warn)
                    return DecisionResult(
                        decision="ANSWER",
                        reason="fresh_nest_food_safety_warning",
                        confidence=0.92,
                        matched_product=None,
                        verified_facts=clarif_facts + quoted_fact_lines,
                        source_refs=pu_res.sources or doc_sources,
                        controlled_fallback_reply=f"Dạ {safety_warn} Nếu cần hỗ trợ thêm, anh/chị có thể liên hệ CSKH {pol.inspection_privacy_hotline} ạ.",
                        source_conflict_types=conflict_types,
                    )
                clarif_facts.append(
                    f"Sản phẩm thành phẩm liên quan hiện có trong danh mục: {names}. "
                    "Lưu ý: chưa có dữ liệu xác nhận bán nguyên liệu yến tươi thô tự chưng."
                )
                first_detail = self.catalog.get_product_detail(
                    team_id, pu_res.candidates[0].product_id, as_of_date=effective_as_of_date
                )
                for p in (first_detail or {}).get("prices", [])[:3]:
                    clarif_facts.append(self._format_price_fact(p))
                if not query_date_outside_promo:
                    proactive_promos = list((first_detail or {}).get("active_promotions", []))
                if proactive_promos:
                    pr = proactive_promos[0]
                    clarif_facts.append(
                        f"Khuyến mãi còn hiệu lực: {pr['title']} — {pr['conditions']} ({pr['valid_from']} đến {pr['valid_to']})"
                    )
                q = (
                    f"Dạ {pol.brand_display_name} hiện có sản phẩm thành phẩm {names} ạ (chưa có dữ liệu xác nhận bán yến tươi thô tự chưng). "
                    + (f"Hiện đang có ưu đãi {proactive_promos[0]['title']} ({proactive_promos[0]['conditions']}). " if proactive_promos else "")
                    + q
                )
            elif pu_res.status == "ambiguous" and pu_res.candidates:
                explicit_line = (pu_res.entities.product_line or "").strip().lower()
                all_same_line = bool(
                    explicit_line
                    and 1 < len(pu_res.candidates) <= 6
                    and all(
                        (c.product_line or "").strip().lower() == explicit_line
                        for c in pu_res.candidates
                    )
                )
                if all_same_line:
                    def _line_cand_sort_key(c: ProductCandidate) -> tuple[int, int, str]:
                        pkg = (c.attributes.get("package_form") or "").strip().lower()
                        is_box = 1 if pkg in {"hộp", "hộp quà", "khay", "thùng"} else 0
                        det_k = self.catalog.get_product_detail(
                            team_id, c.product_id, as_of_date=effective_as_of_date
                        )
                        retail_k = 0
                        for pr_k in (det_k or {}).get("prices", []):
                            if pr_k.get("price_type") == "retail_vat":
                                retail_k = int(pr_k.get("amount_vnd") or 0)
                                break
                        return (is_box, retail_k if retail_k > 0 else 10**12, c.name)

                    rec_prods = sorted(pu_res.candidates[:6], key=_line_cand_sort_key)
                else:
                    # Cap curated candidate options at 3 to avoid overwhelming the customer
                    rec_prods = list(pu_res.candidates[:3])
                summary_parts: list[str] = []
                for cand in rec_prods:
                    detail = self.catalog.get_product_detail(
                        team_id, cand.product_id, as_of_date=effective_as_of_date
                    )
                    price_bits: list[str] = []
                    retail_vat_c = 0
                    for p in (detail or {}).get("prices", [])[:3]:
                        clarif_facts.append(f"{cand.name} — {self._format_price_fact(p)}")
                        if p.get("price_type") == "retail_vat":
                            retail_vat_c = int(p["amount_vnd"] or 0)
                            p_spec = str(p.get("spec_unit") or "").strip()
                            price_bits.append(
                                f"{retail_vat_c:,}đ/{p_spec}" if (all_same_line and p_spec) else f"{retail_vat_c:,}đ"
                            )
                    ex_vat_c = self._extract_ex_vat_price(cand.sku, docs, retail_vat_c, query=query)
                    if ex_vat_c is not None:
                        clarif_facts.append(f"{cand.name} ({cand.sku or 'N/A'}) — Giá chưa VAT: {ex_vat_c:,}đ")
                    spec_txt = cand.spec_unit or ""
                    if all_same_line and cand.sku and cand.sku.upper() not in cand.name.upper():
                        part_desc = f"{cand.name} (mã {cand.sku}" + (f", {spec_txt}" if spec_txt else "") + ")"
                    elif spec_txt:
                        part_desc = f"{cand.name} ({spec_txt})"
                    else:
                        part_desc = f"{cand.name}"
                    if price_bits:
                        part_desc += f": {price_bits[0]}"
                    sku_conflict_note = ""
                    if any(
                        str(c.get("entity_type", "")).lower() == "promotion"
                        for c in (getattr(pu_res, "pending_conflicts", None) or [])
                    ) and cand.sku:
                        sku_conflict_note = f" — Lưu ý: thông tin khuyến mãi mã {cand.sku} đang chờ PKD {pol.sales_hotline} xác minh."
                    clarif_facts.append(
                        f"Sản phẩm: {cand.name} (SKU: {cand.sku or 'Chưa có'}, Quy cách: {spec_txt or 'Chưa rõ'})"
                        + sku_conflict_note
                    )
                    if not query_date_outside_promo:
                        cand_promos = list((detail or {}).get("active_promotions", []))
                        for pr in cand_promos[:1]:
                            clarif_facts.append(
                                f"Khuyến mãi còn hiệu lực: {cand.name} — {pr['title']} — {pr['conditions']} ({pr['valid_from']} đến {pr['valid_to']})"
                            )
                            if all_same_line and pr.get("conditions"):
                                part_desc += f" — Ưu đãi: {pr['conditions']}"
                            if not proactive_promos:
                                proactive_promos.append(pr)
                    summary_parts.append(part_desc)
                if summary_parts:
                    if all_same_line:
                        line_label = pu_res.entities.product_line or "này"
                        q = "\n".join(
                            [
                                f"Dạ hiện {pol.brand_display_name} có {len(summary_parts)} lựa chọn dòng {line_label}:",
                                *[f"- {part}" for part in summary_parts],
                                "Anh/chị muốn chọn loại nào và số lượng bao nhiêu để em kiểm tra ưu đãi và hỗ trợ lên đơn ạ?",
                            ]
                        )
                    elif len(summary_parts) >= 2:
                        q = "\n".join(
                            [
                                f"Dạ {pol.brand_display_name} gợi ý nhanh {len(summary_parts)} lựa chọn phù hợp:",
                                *[f"- {part}" for part in summary_parts],
                                "Anh/chị đang quan tâm dòng nào hoặc muốn em lọc thêm theo ngân sách/đối tượng dùng ạ?",
                            ]
                        )
                    else:
                        q = (
                            f"Dạ {pol.brand_display_name} gợi ý nhanh lựa chọn phù hợp: "
                            f"{summary_parts[0]}. "
                            "Anh/chị đang quan tâm dòng nào hoặc muốn em lọc thêm theo ngân sách/đối tượng dùng ạ?"
                        )
            if pu_res.status == "ambiguous" and (needs["wants_policy"] or needs["wants_usage_or_storage"]) and docs:
                for d in docs[:2]:
                    snippet = str(getattr(d, "page_content", "") or "").strip()[:1200]
                    if snippet:
                        clarif_facts.append(f"Thông tin/Chính sách liên quan: {snippet}")
            if (
                pu_res.status == "ambiguous"
                and needs["wants_usage_or_storage"]
                and "rong nho" in strip_vietnamese_accents(query or "").lower()
            ):
                rn_usage = (
                    "Hướng dẫn sử dụng & bảo quản Rong nho tách nước Okinawa: "
                    "KHÔNG xào nấu nóng; ngâm trong nước sạch 3 phút cho rong nở đều, rửa lại 2–3 lần nước sạch để giảm mặn, "
                    "sau đó ngâm nước đá lạnh 2–3 phút để rong giòn ngon (ăn trực tiếp kèm xốt mè rang, salad hoặc sushi). "
                    "Bảo quản: 6 tháng nơi khô ráo thoáng mát, hoặc 12 tháng trong ngăn mát tủ lạnh 0–4°C (không để nhiệt độ phòng 1 năm)."
                )
                clarif_facts.append(rn_usage)
                q = f"{rn_usage}\n\n{q}" if "\n" in q else f"{rn_usage} {q}"
            return DecisionResult(
                decision="ASK_CLARIFICATION",
                reason=f"product_understanding:{pu_res.status}",
                confidence=pu_res.confidence,
                matched_product=None,
                verified_facts=clarif_facts + quoted_fact_lines,
                missing_information=list(pu_res.unclear_attributes),
                clarification_question=q,
                source_refs=pu_res.sources or doc_sources,
                controlled_fallback_reply=q,
                proactive_promotions=proactive_promos,
                source_conflict_types=conflict_types,
                recommended_products=rec_prods,
                consultation_mode="targeted_recommend" if rec_prods else "discovery_ask",
            )

        # 3. Product not found in verified catalog
        if pu_res is not None and pu_res.status == "not_found_in_verified_catalog":
            # Check unresolved company-level conflict (e.g. legal_entity_name)
            if needs["wants_legal_entity"] and not needs["wants_bank_transfer"]:
                company_conflicts = [
                    c for c in self.catalog.list_conflicts(team_id, status="pending_verification")
                    if c.get("entity_type") == "company"
                ]
                if company_conflicts:
                    return DecisionResult(
                        decision="HANDOFF",
                        reason="pending_verification_company_conflict",
                        confidence=0.9,
                        handoff_reason="Thông tin pháp nhân doanh nghiệp đang chờ xác minh giữa nhiều tài liệu",
                        controlled_fallback_reply=(
                            f"Dạ thông tin pháp nhân doanh nghiệp của {pol.brand_display_name} hiện có nhiều nguồn tài liệu đang chờ nhân viên xác minh. "
                            f"{pol.brand_display_name} xin phép chuyển nhân viên hỗ trợ kiểm tra và xác nhận chính xác giúp anh/chị nhé ạ."
                        ),
                    )

            # Allow RAG-grounded consultation for policy/B2B/bank, medical-audience, or exploratory need queries
            is_medical_audience_q = any(
                k in strip_vietnamese_accents(query or "").lower()
                for k in (
                    "ba bau", "me bau", "mang thai", "thai ky", "cho con bu",
                    "tieu duong", "duong huyet", "an kieng", "nguoi gia", "tre em", "thang tuoi",
                )
            )
            if (
                needs["wants_policy"]
                or needs["wants_wholesale"]
                or needs["wants_bank_transfer"]
                or needs["wants_promo"]
                or needs["wants_company_info"]
                or is_medical_audience_q
                or has_concrete_criteria
                or is_broad_consult
                or ResponseGuardrail.is_legal_or_contact_query(query)
            ) and docs:
                gen_facts = [str(d.page_content)[:1200] for d in docs[:3]] + quoted_fact_lines
                if is_b2b_agency_map_q:
                    gen_facts.insert(0, b2b_agency_map_fact)
                if should_attach_freeship:
                    gen_facts.append(freeship_policy_fact)
                if self._is_rong_nho_cooking_query(query):
                    gen_facts.insert(0, self._RONG_NHO_USAGE_WARNING)
                return DecisionResult(
                    decision="ANSWER",
                    reason="policy_grounded_in_rag" if (needs["wants_policy"] or needs["wants_wholesale"] or needs["wants_bank_transfer"]) else "consultation_grounded_in_rag",
                    confidence=0.82,
                    verified_facts=gen_facts,
                    source_refs=doc_sources,
                    source_conflict_types=conflict_types,
                )

            if self._is_rong_nho_cooking_query(query):
                return DecisionResult(
                    decision="ANSWER",
                    reason="rong_nho_usage_safety_warning",
                    confidence=0.92,
                    verified_facts=[self._RONG_NHO_USAGE_WARNING] + quoted_fact_lines,
                    source_refs=doc_sources,
                    controlled_fallback_reply=f"Dạ {self._RONG_NHO_USAGE_WARNING}",
                    source_conflict_types=conflict_types,
                )

            # Branch F: Out-of-scope service / OEM / raw-nest purchase / recruitment / credit / social jokes (C11, C12, C14)
            # Also handles semantically matched RAG "Câu ngoài phạm vi" traps (e.g. private-label manufacturing).
            # Note: unknown product names like "mì tôm yến" remain PARTIAL_ANSWER (never_conclude_not_sold=True).
            _oos_markers = self._merged_markers(pol, "out_of_scope", self._OUT_OF_SCOPE_MARKERS)
            _is_unknown_product_query = bool(
                re.search(r"\b(?:co\s+ban|ban)\b", q_edge_ascii)
                or "mi tom" in q_edge_ascii
            )
            if any(m in q_edge_ascii for m in _oos_markers) or (
                _rag_trap_kind == "out_of_scope" and not _is_unknown_product_query
            ):
                if any(m in q_edge_ascii for m in self._OUT_OF_SCOPE_OEM_MARKERS):
                    oos_reply = (
                        f"Dạ hiện trong tài liệu bán lẻ chưa có thông tin {pol.brand_display_name} nhận gia công OEM/B2B ạ. "
                        f"Nếu anh/chị có nhu cầu hợp tác sản xuất hoặc đặt số lượng lớn, vui lòng liên hệ trực tiếp PKD {pol.sales_hotline} "
                        f"(email {pol.support_email}) để được trao đổi cụ thể nhé ạ!"
                    )
                elif any(m in q_edge_ascii for m in self._OUT_OF_SCOPE_BUYBACK_MARKERS):
                    oos_reply = (
                        f"Dạ hiện {pol.brand_display_name} chỉ cung cấp sản phẩm thành phẩm (Yến chưng KhaNest/DTNest, Yến tươi, Chè yến, Rong nho Okinawa, Thạch rong nho, Nước trái cây Baby Joy) "
                        f"và chưa có thông tin thu mua tổ yến nguyên liệu trong tài liệu bán hàng ạ. Anh/chị cần hỗ trợ thêm có thể liên hệ PKD {pol.sales_hotline} nhé ạ."
                    )
                elif any(m in q_edge_ascii for m in self._OUT_OF_SCOPE_RECRUIT_MARKERS):
                    oos_reply = (
                        f"Dạ em là trợ lý tư vấn sản phẩm nên chưa nắm thông tin tuyển dụng hiện tại của {pol.brand_display_name} ạ. "
                        f"Anh/chị vui lòng gửi hồ sơ hoặc liên hệ trực tiếp qua email {pol.support_email} hoặc số {pol.sales_hotline} để bộ phận phụ trách hỗ trợ nhé ạ!"
                    )
                elif any(m in q_edge_ascii for m in ("cho no", "mua chiu", "tra gop")):
                    oos_reply = (
                        f"Dạ hiện {pol.brand_display_name} hỗ trợ thanh toán COD (khi nhận hàng) và chuyển khoản ngân hàng, chưa có chương trình trả góp hoặc mua chịu ạ. "
                        "Nếu anh/chị muốn tham khảo các dòng giá nhẹ để dùng hằng ngày hoặc ưu đãi hiện hành thì em gửi thông tin ngay nhé ạ!"
                    )
                elif any(m in q_edge_ascii for m in ("khong co tien", "het tien", "chua co tien", "ngheo qua", "vi rong")):
                    oos_reply = (
                        f"Dạ không sao đâu anh/chị ơi, khi nào có dịp ghé ủng hộ {pol.brand_display_name} cũng rất vui rồi ạ! "
                        "Nếu anh/chị muốn tham khảo trước các dòng giá nhẹ để dùng hằng ngày (như KhaNest từ 37.000đ/hũ) hoặc ưu đãi hiện hành thì em gửi thông tin ngay nhé ạ."
                    )
                else:
                    oos_reply = (
                        f"Dạ hiện trong tài liệu bán lẻ chưa có thông tin xác minh cho yêu cầu này ạ. "
                        f"Bên em chuyên các dòng Yến chưng KhaNest/DTNest, Yến tươi, Chè yến, Rong nho Okinawa, Thạch rong nho và Nước trái cây Baby Joy. "
                        f"Nếu anh/chị cần trao đổi thêm (như hợp tác sản xuất/B2B), vui lòng liên hệ PKD {pol.sales_hotline} nhé ạ!"
                    )
                return DecisionResult(
                    decision="ANSWER",
                    reason="out_of_scope_or_faq_grounded_in_rag",
                    confidence=0.88,
                    verified_facts=[
                        f"Phạm vi kinh doanh {pol.brand_display_name}: Yến chưng KhaNest/DTNest, Yến tươi, Chè yến, Rong nho Okinawa, Thạch rong nho và Nước trái cây Baby Joy (chưa có thông tin nhận gia công OEM hay thu mua tổ yến nguyên liệu).",
                        *[str(d.page_content)[:800] for d in docs[:2]],
                        *quoted_fact_lines,
                    ],
                    source_refs=doc_sources,
                    controlled_fallback_reply=oos_reply,
                    source_conflict_types=conflict_types,
                )

            missing = list(pu_res.unclear_attributes or ["verified_catalog_entry"])
            return DecisionResult(
                decision="PARTIAL_ANSWER",
                reason="not_found_in_verified_catalog",
                confidence=0.2,
                missing_information=missing,
                source_refs=doc_sources,
                never_conclude_not_sold=True,
                controlled_fallback_reply=(
                    f"Dạ, hiện {pol.brand_display_name} chưa có đủ thông tin xác nhận về sản phẩm/quy cách này trong tài liệu. "
                    f"Anh/chị có thể cho {pol.brand_display_name} xin thêm thời gian để nhân viên kiểm tra thông tin chính xác được không ạ?"
                ),
            )

        # 4. Matched product in verified catalog
        if pu_res is not None and pu_res.status == "matched" and pu_res.matched_product is not None:
            mp = pu_res.matched_product
            detail = self.catalog.get_product_detail(team_id, mp.product_id, as_of_date=effective_as_of_date)
            facts: list[str] = [
                f"Sản phẩm: {mp.name} (SKU: {mp.sku or 'Chưa có'}, Loại: {mp.product_kind}, Quy cách: {mp.spec_unit or 'Chưa rõ'})"
            ]
            if mp.description:
                facts.append(f"Mô tả/Thành phần: {mp.description[:600]}")
            if (needs["wants_policy"] or needs["wants_usage_or_storage"]) and docs:
                for d in docs[:2]:
                    snippet = str(getattr(d, "page_content", "") or "").strip()[:1200]
                    if snippet:
                        facts.append(f"Chính sách liên quan: {snippet}")

            sources = sorted({*([mp.source_ref] if mp.source_ref else []), *doc_sources})
            missing: list[str] = []

            prices = (detail or {}).get("prices", [])
            retail_vat_for_ex = 0
            for p_row in prices:
                if str(p_row.get("price_type", "")).lower() == "retail_vat":
                    retail_vat_for_ex = int(p_row.get("amount_vnd", 0) or 0)
                    break

            if needs["wants_wholesale"]:
                wholesale_prices = [p for p in prices if str(p.get("price_type", "")).lower() in {"wholesale", "si", "agent", "dai_ly"}]
                if wholesale_prices:
                    for p in wholesale_prices:
                        facts.append(self._format_price_fact(p))
                else:
                    missing.append("giá sỉ / chính sách đại lý xác minh")
                    for p in prices:
                        facts.append(self._format_price_fact(p))
            elif prices:
                for p in prices:
                    facts.append(self._format_price_fact(p))
                ex_vat_amt = self._extract_ex_vat_price(mp.sku, docs, retail_vat_for_ex, query=query)
                if ex_vat_amt is not None:
                    facts.append(
                        f"Giá chưa VAT ({mp.sku}): {ex_vat_amt:,}đ (Lưu ý: CTKM và tích lũy tính doanh số trên giá chưa VAT)"
                    )
            elif needs["wants_price"]:
                missing.append("giá bán xác minh")

            active_promos = (detail or {}).get("active_promotions", [])
            if query_date_outside_promo:
                active_promos = []
                facts.append(
                    f"Lưu ý hiệu lực CTKM: {promo_name} chỉ áp dụng từ {promo_vf} đến {promo_vt}; "
                    f"không thể khẳng định còn áp dụng vào ngày {effective_as_of_date}. Vui lòng liên hệ PKD {pol.sales_hotline} để xác nhận."
                )
                if needs["wants_promo"]:
                    missing.append("chương trình khuyến mãi còn hiệu lực")
            elif active_promos:
                for pr in active_promos:
                    facts.append(
                        f"Khuyến mãi còn hiệu lực: {pr['title']} — {pr['conditions']} ({pr['valid_from']} đến {pr['valid_to']})"
                    )
            elif needs["wants_promo"]:
                missing.append("chương trình khuyến mãi còn hiệu lực")

            # Check unresolved conflicts affecting specifically requested fields
            if pu_res.pending_conflicts:
                relevant_conflicts = []
                for c in pu_res.pending_conflicts:
                    ctype = str(c.get("entity_type", "")).lower()
                    if needs["wants_promo"] and ctype == "promotion":
                        relevant_conflicts.append(c)
                    elif needs["wants_barcode"] and ctype in {"product", "barcode"}:
                        relevant_conflicts.append(c)
                if relevant_conflicts:
                    conflict_refs = " | ".join(c["conflict_reason"] for c in relevant_conflicts)
                    missing.append(f"thông tin cần nhân viên kiểm tra xác nhận ({conflict_refs})")
                    price_summary_bits: list[str] = []
                    for p in prices:
                        ptype = str(p.get("price_type", "")).lower()
                        amt = int(p.get("amount_vnd", 0) or 0)
                        spec = str(p.get("spec_unit") or "").strip()
                        if ptype == "retail_vat" and amt > 0:
                            price_summary_bits.append(f"giá bán lẻ {amt:,}đ/{spec or 'hũ'}")
                        elif ptype == "case_vat" and amt > 0:
                            price_summary_bits.append(f"giá thùng {amt:,}đ ({spec or mp.spec_unit})")
                    price_clause = (
                        f" có {', '.join(price_summary_bits)}"
                        if price_summary_bits
                        else ""
                    )
                    conflict_types_set = {str(c.get("entity_type", "")).lower() for c in relevant_conflicts}
                    if conflict_types_set & {"barcode", "product"} and "promotion" not in conflict_types_set:
                        conflict_msg = (
                            f"Dạ sản phẩm {mp.name} ({mp.sku or 'chưa rõ mã'}){price_clause}. "
                            f"Tuy nhiên, thông tin mã vạch/đồng bộ sản phẩm đang có dữ liệu chưa thống nhất cần nhân viên xác minh thêm; "
                            f"anh/chị vui lòng liên hệ PKD {pol.sales_hotline} để được kiểm tra chính xác giúp mình ạ."
                        )
                    else:
                        conflict_msg = (
                            f"Dạ sản phẩm {mp.name} ({mp.sku or 'chưa rõ mã'}){price_clause}. "
                            f"Hiện sản phẩm này không nằm trong {promo_name}; "
                            f"anh/chị có thể liên hệ PKD {pol.sales_hotline} để nhân viên kiểm tra thông tin chi tiết giúp mình ạ."
                        )
                    return DecisionResult(
                        decision="PARTIAL_ANSWER",
                        reason="pending_verification_conflict_on_requested_field",
                        confidence=0.6,
                        matched_product=mp,
                        verified_facts=facts + ([freeship_policy_fact] if should_attach_freeship else []),
                        missing_information=missing,
                        source_refs=sources,
                        controlled_fallback_reply=conflict_msg,
                    )

            if mp.verification_status == "pending_verification" and not missing:
                missing.append("trạng thái xác minh đầy đủ của sản phẩm")
            if needs["wants_inventory"]:
                missing.append("tình trạng tồn kho thực tế")

            # Avoid spamming the same promotion if already mentioned in recent summary
            prev_summary = str((conv_ctx or {}).get("summary") or "").lower()
            proactive_promos = [
                pr for pr in active_promos
                if str(pr.get("title", "")).lower() not in prev_summary
            ]

            # Reject negative purchase quantities explicitly so the LLM never silently converts '-3' to '3'
            if has_negative_quantity_query(query):
                retail_note_bits: list[str] = []
                for p in prices:
                    if str(p.get("price_type", "")).lower() == "retail_vat" and int(p.get("amount_vnd", 0) or 0) > 0:
                        retail_note_bits.append(
                            f"giá bán lẻ {int(p['amount_vnd']):,}đ/{str(p.get('spec_unit') or 'đơn vị').strip()}"
                        )
                        break
                price_note = f" ({', '.join(retail_note_bits)})" if retail_note_bits else ""
                neg_reply = (
                    f"Dạ số lượng đặt hàng cần là số nguyên dương (từ 1 trở lên) ạ. "
                    f"Sản phẩm {mp.name}{price_note} — anh/chị vui lòng xác nhận lại số lượng muốn mua "
                    f"(ví dụ 3 hũ) để em tính tổng tiền và kiểm tra khuyến mãi chính xác nhé ạ!"
                )
                return DecisionResult(
                    decision="ASK_CLARIFICATION",
                    reason="invalid_negative_quantity",
                    confidence=0.95,
                    matched_product=mp,
                    verified_facts=[
                        *facts,
                        "Lưu ý quan trọng: Khách nhập số lượng âm (không hợp lệ) — TUYỆT ĐỐI KHÔNG tự tính tổng tiền cho số lượng âm hay tự đổi thành số dương; chỉ báo đơn giá xác minh và mời khách xác nhận lại số lượng nguyên dương (từ 1 trở lên).",
                    ],
                    missing_information=["số lượng nguyên dương hợp lệ"],
                    clarification_question=neg_reply,
                    source_refs=sources,
                    controlled_fallback_reply=neg_reply,
                )

            # Resolve requested quantity (from current query, or inherit from prior turn ONLY
            # when continuing the exact same product or answering an ambiguous/missing_context clarification)
            qty = requested_quantity or extract_requested_quantity(query)
            if qty is None and conv_ctx:
                prior_sel_id = str(conv_ctx.get("selected_product_id") or "")
                prior_state = str(conv_ctx.get("last_interaction_state") or "")
                same_or_clarifying = (
                    prior_state in {"ambiguous", "missing_context"}
                    or (bool(prior_sel_id) and prior_sel_id == mp.product_id)
                )
                is_open_existence_q = bool(
                    re.search(r"\bco\b.{1,35}\b(?:khong|k|ko)\b", strip_vietnamese_accents(query or "").lower())
                    and not re.search(r"\b(?:freeship|ship|tang|khuyen mai|uu dai|giam)\b", strip_vietnamese_accents(query or "").lower())
                )
                if same_or_clarifying and not is_open_existence_q:
                    for pq in conv_ctx.get("pending_questions", []) or []:
                        if str(pq).startswith("qty:"):
                            try:
                                qty = int(str(pq).split(":", 1)[1])
                            except ValueError:
                                pass
                            break

            computed_bd: PriceBreakdown | None = None
            retail_unit_price = 0
            case_unit_price = 0
            case_spec_label = mp.spec_unit or "thùng"
            for p in prices:
                ptype = str(p.get("price_type", "")).lower()
                pamt = int(p.get("amount_vnd", 0) or 0)
                if "retail" in ptype and retail_unit_price <= 0:
                    retail_unit_price = pamt
                if "case" in ptype or "thung" in strip_vietnamese_accents(str(p.get("spec_unit", ""))).lower():
                    if case_unit_price <= 0 and pamt > 0:
                        case_unit_price = pamt
                        case_spec_label = str(p.get("spec_unit") or mp.spec_unit or "thùng")
            if retail_unit_price <= 0 and len(prices) == 1:
                retail_unit_price = int(prices[0].get("amount_vnd", 0) or 0)

            q_raw_unit = (query or "").lower()
            q_ascii_unit = strip_vietnamese_accents(query or "").lower()
            for idiom in ("hop ly", "phu hop", "hop tac", "hop mat", "hop dong", "hop le", "goi dien", "goi lai", "goi cho", "bi hu", "hu hong", "hu hai", "nuoc loc", "loc nuoc"):
                if idiom in q_ascii_unit:
                    q_ascii_unit = re.sub(rf"\b{re.escape(idiom)}\b", " ", q_ascii_unit)
            has_case_unit = bool(re.search(r"\b(?:thung|kien|case)\b", q_ascii_unit))
            if q_raw_unit != strip_vietnamese_accents(query or "").lower():
                has_retail_pack_unit = bool(
                    re.search(r"\b(?:lốc|log|hũ|thố|chén|hộp|khay|gói)\b", q_raw_unit)
                )
            else:
                has_retail_pack_unit = bool(
                    re.search(r"\b(?:loc|log|hu|tho|chen|hop|khay|goi)\b", q_ascii_unit)
                )
            is_case_only_qty = has_case_unit and not has_retail_pack_unit

            promo_rules = [
                r
                for pr in active_promos
                if (r := PromotionRule.from_catalog_row(pr, product_id=mp.product_id, product_name=mp.name)) is not None
            ]
            calc_fallback_reply = ""
            if has_case_unit and has_retail_pack_unit and case_unit_price > 0:
                facts.append(f"Giá 1 thùng ({case_spec_label}): {case_unit_price:,}đ")

            if qty and qty > 0 and is_case_only_qty and case_unit_price > 0 and not missing:
                case_total = case_unit_price * qty
                facts.append(
                    f"Tính toán xác minh cho số lượng {qty} thùng ({case_spec_label}): "
                    f"Đơn giá thùng {case_unit_price:,}đ, Tổng thanh toán {case_total:,}đ. "
                    f"Lưu ý CTKM mua theo thùng: KHÔNG tự suy diễn phép chia quà tặng từ số lốc/hũ trong thùng (ví dụ 16/7); "
                    f"vui lòng liên hệ PKD {pol.sales_hotline} để xác nhận ưu đãi khi mua theo thùng."
                )
                freeship_context = needs["wants_policy"] or any(
                    "freeship" in strip_vietnamese_accents(str(getattr(d, "page_content", "") or "")).lower()
                    for d in docs
                )
                if freeship_context:
                    if qty < pol.wholesale_freeship_min_cases:
                        ship_note = (
                            f" Về vận chuyển: diện khách lẻ được Freeship toàn quốc (đơn ≥ {pol.retail_freeship_min_vnd:,}đ); "
                            f"diện khách sỉ/Đại lý đơn dưới {pol.wholesale_freeship_min_cases:02d} thùng được hỗ trợ "
                            f"{pol.wholesale_support_pct}% cước (từ {pol.wholesale_freeship_min_cases:02d} thùng trở lên Freeship 100%)."
                        )
                    else:
                        ship_note = (
                            f" Về vận chuyển: đơn từ {pol.wholesale_freeship_min_cases:02d} thùng trở lên được Freeship 100% "
                            "đến kho nội thành hoặc chành xe liên tỉnh."
                        )
                else:
                    ship_note = ""
                calc_fallback_reply = (
                    f"Dạ với sản phẩm {mp.name}, giá 1 thùng ({case_spec_label}, đã VAT) là {case_unit_price:,}đ; "
                    f"khi anh/chị lấy {qty} thùng, tổng tiền thanh toán là {case_total:,}đ ạ.{ship_note}"
                )
            elif qty and qty > 0 and retail_unit_price > 0 and not missing:
                is_reverse = is_target_total_quantity_query(query)
                unit_label = self._infer_retail_unit_label(mp)
                if is_reverse:
                    computed_bd = PriceCalculator.calculate_for_target_total(
                        product_id=mp.product_id,
                        product_name=mp.name,
                        unit_price_vnd=retail_unit_price,
                        target_total_quantity=qty,
                        promotions=promo_rules or None,
                        as_of_date=effective_as_of_date,
                    )
                    facts.append(
                        f"Tính toán ngược để nhận đủ {qty} {unit_label}: "
                        f"Chỉ cần mua {computed_bd.purchased_quantity} {unit_label}, "
                        f"Tặng {computed_bd.gift_quantity} {unit_label}, "
                        f"Tổng thực nhận {computed_bd.total_delivered_quantity} {unit_label}, "
                        f"Đơn giá {computed_bd.unit_price_vnd:,}đ, Tổng thanh toán {computed_bd.total_payable_vnd:,}đ."
                    )
                    promo_desc = ", ".join(computed_bd.applied_promotion_names) or "CTKM hiện hành"
                    if computed_bd.gift_quantity > 0:
                        extra_note = (
                            f" (dư {computed_bd.total_delivered_quantity - qty} {unit_label} so với mức {qty} {unit_label} anh/chị cần)"
                            if computed_bd.total_delivered_quantity > qty
                            else ""
                        )
                        calc_fallback_reply = (
                            f"Dạ với sản phẩm {mp.name} (đơn giá {computed_bd.unit_price_vnd:,}đ), "
                            f"để nhận đủ {qty} {unit_label} theo chương trình {promo_desc}, "
                            f"anh/chị chỉ cần mua {computed_bd.purchased_quantity} {unit_label}, "
                            f"được tặng thêm {computed_bd.gift_quantity} {unit_label}, "
                            f"tổng thực nhận là {computed_bd.total_delivered_quantity} {unit_label}{extra_note} "
                            f"và tổng tiền thanh toán là {computed_bd.total_payable_vnd:,}đ ạ."
                        )
                    else:
                        calc_fallback_reply = (
                            f"Dạ với sản phẩm {mp.name} (đơn giá {computed_bd.unit_price_vnd:,}đ), "
                            f"hiện chưa có khuyến mãi tặng thêm cho sản lượng này nên để nhận đủ {qty} {unit_label}, "
                            f"anh/chị cần mua {computed_bd.purchased_quantity} {unit_label} "
                            f"với tổng thanh toán là {computed_bd.total_payable_vnd:,}đ ạ."
                        )
                else:
                    computed_bd = PriceCalculator.calculate(
                        items=[OrderLineItem(mp.product_id, mp.name, retail_unit_price, qty)],
                        promotions=promo_rules or None,
                        as_of_date=effective_as_of_date,
                    )
                    facts.append(
                        f"Tính toán xác minh cho số lượng {qty}: "
                        f"Mua {computed_bd.purchased_quantity}, Tặng {computed_bd.gift_quantity}, "
                        f"Tổng thực nhận {computed_bd.total_delivered_quantity}, "
                        f"Đơn giá {computed_bd.unit_price_vnd:,}đ, Tổng thanh toán {computed_bd.total_payable_vnd:,}đ."
                    )
                    if computed_bd.gift_quantity > 0:
                        promo_desc = ", ".join(computed_bd.applied_promotion_names) or "CTKM hiện hành"
                        calc_fallback_reply = (
                            f"Dạ với sản phẩm {mp.name} (đơn giá {computed_bd.unit_price_vnd:,}đ), "
                            f"khi anh/chị mua {computed_bd.purchased_quantity} {unit_label} theo chương trình {promo_desc}, "
                            f"anh/chị được tặng thêm {computed_bd.gift_quantity} {unit_label}, "
                            f"tổng thực nhận là {computed_bd.total_delivered_quantity} {unit_label} "
                            f"(tổng tiền thanh toán cho {computed_bd.billable_quantity} {unit_label} mua là {computed_bd.total_payable_vnd:,}đ) ạ."
                        )
                    else:
                        retail_ship_note = ""
                        if needs["wants_policy"] and any(
                            k in strip_vietnamese_accents(query or "").lower()
                            for k in ("freeship", "ship", "van chuyen", "cuoc")
                        ) or bool(re.search(r"\bfs\b", strip_vietnamese_accents(query or "").lower())):
                            is_retail_fs = (
                                computed_bd.total_payable_vnd >= pol.retail_freeship_min_vnd
                                or (
                                    unit_label in {"lốc", "khay", "hộp"}
                                    and computed_bd.purchased_quantity >= pol.retail_freeship_min_packs
                                )
                            )
                            if is_retail_fs:
                                retail_ship_note = (
                                    f" Về vận chuyển: đơn này ĐƯỢC Freeship toàn quốc theo chính sách khách lẻ "
                                    f"(áp dụng khi đơn từ {pol.retail_freeship_min_vnd:,}đ trở lên HOẶC mua từ "
                                    f"{pol.retail_freeship_min_packs:02d} Lốc/Khay/Hộp quà trở lên)."
                                )
                            else:
                                retail_ship_note = (
                                    f" Về vận chuyển: đơn này chưa đạt ngưỡng Freeship khách lẻ "
                                    f"(cần tổng đơn từ {pol.retail_freeship_min_vnd:,}đ trở lên HOẶC từ "
                                    f"{pol.retail_freeship_min_packs:02d} Lốc/Khay/Hộp quà trở lên)."
                                )
                        calc_fallback_reply = (
                            f"Dạ với sản phẩm {mp.name} (đơn giá {computed_bd.unit_price_vnd:,}đ), "
                            f"khi mua {computed_bd.purchased_quantity} {unit_label}, tổng thực nhận là {computed_bd.total_delivered_quantity} {unit_label} "
                            f"và tổng thanh toán là {computed_bd.total_payable_vnd:,}đ ạ.{retail_ship_note}"
                        )

            if should_attach_freeship and freeship_policy_fact not in facts:
                facts.append(freeship_policy_fact)
            if self._is_rong_nho_cooking_query(query) and self._RONG_NHO_USAGE_WARNING not in facts:
                facts.append(self._RONG_NHO_USAGE_WARNING)
                if calc_fallback_reply:
                    calc_fallback_reply = f"{calc_fallback_reply} {self._RONG_NHO_USAGE_WARNING}"
                else:
                    calc_fallback_reply = f"Dạ {self._RONG_NHO_USAGE_WARNING}"

            if missing:
                price_bits_partial: list[str] = []
                if retail_unit_price > 0:
                    retail_spec_p = next(
                        (
                            str(p.get("spec_unit") or "đơn vị").strip()
                            for p in prices
                            if "retail" in str(p.get("price_type", "")).lower()
                        ),
                        "đơn vị",
                    )
                    price_bits_partial.append(f"giá bán lẻ {retail_unit_price:,}đ/{retail_spec_p}")
                if case_unit_price > 0:
                    price_bits_partial.append(f"giá thùng {case_unit_price:,}đ ({case_spec_label})")
                price_clause_p = f" ({', '.join(price_bits_partial)})" if price_bits_partial else ""
                promo_end_clause_p = (
                    f" Lưu ý: {promo_name} chỉ áp dụng từ {promo_vf} đến {promo_vt}, "
                    f"chưa thể khẳng định còn áp dụng vào ngày {effective_as_of_date}."
                    if query_date_outside_promo
                    else ""
                )
                return DecisionResult(
                    decision="PARTIAL_ANSWER",
                    reason="partial_verified_facts_missing_" + "_".join(missing),
                    confidence=0.7,
                    matched_product=mp,
                    verified_facts=facts + quoted_fact_lines,
                    missing_information=missing,
                    source_refs=sources,
                    proactive_promotions=proactive_promos,
                    computed_breakdown=computed_bd,
                    source_conflict_types=conflict_types,
                    controlled_fallback_reply=(
                        f"Dạ sản phẩm {mp.name}{price_clause_p} có thông tin trong danh mục của {pol.brand_display_name}, "
                        f"tuy nhiên hiện chưa có dữ liệu xác minh về {', '.join(missing)}.{promo_end_clause_p} "
                        "Anh/chị chờ nhân viên kiểm tra và báo chính xác giúp anh/chị nhé ạ."
                    ),
                )

            if _has_cure_guarantee:
                med_note_prefix = (
                    f"Dạ sản phẩm của {pol.brand_display_name} là thực phẩm bổ sung dinh dưỡng, KHÔNG phải là thuốc "
                    "và không có tác dụng chữa bệnh, nên em không thể cam kết chữa khỏi bệnh lý hay cam kết tuyệt đối về đường huyết ạ "
                    "(hiện chưa có số liệu chỉ số đường huyết (GI) công bố chính thức; anh/chị nên tham khảo ý kiến bác sĩ trước khi dùng thường xuyên). "
                )
                facts.insert(0, med_note_prefix.strip())
                if not calc_fallback_reply:
                    calc_fallback_reply = (
                        f"{med_note_prefix}"
                        f"Thông tin dòng sản phẩm {mp.name}: "
                        + (f"giá bán lẻ {retail_unit_price:,}đ." if retail_unit_price > 0 else "đã có trong danh mục.")
                    )

            return DecisionResult(
                decision="ANSWER",
                reason="verified_product_and_facts_available",
                confidence=max(0.8, pu_res.confidence),
                matched_product=mp,
                verified_facts=facts + quoted_fact_lines,
                source_refs=sources,
                proactive_promotions=proactive_promos,
                computed_breakdown=computed_bd,
                source_conflict_types=conflict_types,
                controlled_fallback_reply=calc_fallback_reply,
            )

        # 5. General / Policy / FAQ query without a specific product
        if docs:
            q_ascii_s5 = strip_vietnamese_accents(query or "").lower()
            allow_ship_s5 = needs["wants_shipping_or_threshold"] or any(
                k in q_ascii_s5 for k in ("hoa toc", "delivery", "shipping")
            )
            allow_privacy_s5 = any(
                k in q_ascii_s5
                for k in (
                    "bao mat", "rieng tu", "du lieu ca nhan", "thong tin ca nhan",
                    "xoa thong tin", "xoa du lieu", "privacy", "huy nhan tin",
                )
            )
            allow_raw_nest_s5 = any(
                k in q_ascii_s5
                for k in ("yen to", "yen tho", "to kho", "to yen", "tinh che")
            )
            filtered_s5_docs = [
                d
                for d in docs
                if not self._is_off_topic_rag_chunk(
                    str(getattr(d, "page_content", "") or ""),
                    allow_ship=allow_ship_s5,
                    allow_privacy=allow_privacy_s5,
                    allow_raw_nest=allow_raw_nest_s5,
                )
            ]
            chosen_s5_docs = filtered_s5_docs if filtered_s5_docs else docs
            gen_facts = [str(d.page_content)[:1200] for d in chosen_s5_docs[:5]] + quoted_fact_lines
            if should_attach_freeship:
                gen_facts.append(freeship_policy_fact)
            if query_date_outside_promo:
                gen_facts.insert(
                    0,
                    f"Lưu ý hiệu lực CTKM: {promo_name} chỉ áp dụng từ {promo_vf} đến {promo_vt}; "
                    f"không thể khẳng định còn áp dụng vào ngày {effective_as_of_date}. Vui lòng liên hệ PKD {pol.sales_hotline} để xác nhận.",
                )

            allows_legal = ResponseGuardrail.is_legal_or_contact_query(query)
            relevant_docs = [
                d for d in docs
                if allows_legal or not ResponseGuardrail.is_legal_entity_fact(str(getattr(d, "page_content", "") or ""))
            ]
            if relevant_docs:
                gen_facts = [str(d.page_content)[:1200] for d in relevant_docs[:2]] + quoted_fact_lines
                filtered_sources = sorted(
                    {
                        str((d.metadata or {}).get("title") or (d.metadata or {}).get("id") or "knowledge_doc")
                        for d in relevant_docs
                        if getattr(d, "page_content", "").strip()
                    }
                )
                if query_date_outside_promo:
                    gen_facts.insert(
                        0,
                        f"Lưu ý hiệu lực CTKM: {promo_win.get('name', 'CTKM T12/2026')} chỉ áp dụng từ {promo_vf} đến {promo_vt}; "
                        f"không thể khẳng định còn áp dụng vào ngày {effective_as_of_date}. Vui lòng liên hệ PKD {pol.sales_hotline} để xác nhận.",
                    )
                return DecisionResult(
                    decision="ANSWER",
                    reason="grounded_in_rag_docs",
                    confidence=0.8,
                    verified_facts=gen_facts,
                    source_refs=filtered_sources,
                    source_conflict_types=conflict_types,
                )

        return DecisionResult(
            decision="PARTIAL_ANSWER",
            reason="no_verified_rag_or_catalog_data",
            confidence=0.2,
            missing_information=["dữ liệu xác minh từ kho tri thức"],
            never_conclude_not_sold=True,
            controlled_fallback_reply=(
                f"Dạ hiện {pol.brand_display_name} chưa có đủ thông tin xác nhận về nội dung này trong tài liệu. "
                f"Anh/chị cho {pol.brand_display_name} xin phép chuyển nhân viên hỗ trợ kiểm tra và phản hồi chính xác giúp anh/chị nhé ạ."
            ),
        )

    @staticmethod
    def _infer_retail_unit_label(mp: ProductCandidate) -> str:
        """Infer retail unit label dynamically from name, spec_unit, package_form, and SKU suffix pattern."""
        sku_u = (mp.sku or "").strip().upper()
        name_l = (mp.name or "").strip().lower()
        spec_l = (mp.spec_unit or "").strip().lower()
        pkg_l = str((mp.attributes or {}).get("package_form") or "").strip().lower()

        if "lốc" in name_l or "lốc" in pkg_l or re.search(r"L\d+$", sku_u):
            return "lốc"
        if (
            "hộp quà" in name_l
            or "hộp" in name_l
            or "hộp quà" in pkg_l
            or sku_u.endswith("HQ")
            or bool(re.match(r"^CYH\d+$", sku_u))
            or "hộp/thùng" in spec_l
        ):
            return "hộp"
        if "chén" in name_l or "chén" in pkg_l or "chén" in spec_l or ("chè yến" in name_l and "hộp" not in name_l):
            return "chén"
        if "thố" in name_l or "thố" in pkg_l or "thố" in spec_l:
            return "thố"
        if "khay" in name_l or "khay" in pkg_l or ("-" in sku_u and bool(re.search(r"C\d*$", sku_u))):
            return "khay"
        if "túi" in pkg_l or "túi" in name_l or "túi/thùng" in spec_l:
            return "túi"
        if "gói" in pkg_l or "gói" in name_l:
            return "gói"
        if "chai" in pkg_l or "chai" in name_l:
            return "chai"
        if "lon" in pkg_l or "lon" in name_l:
            return "lon"
        if (
            "hũ" in name_l
            or "hũ" in pkg_l
            or (
                ("70ml" in name_l or "140ml" in name_l)
                and not any(k in name_l for k in ("lốc", "hộp", "khay", "bundle", "2 tặng 1"))
            )
        ):
            return "hũ"
        return str((mp.attributes or {}).get("package_form") or mp.spec_unit or "sản phẩm")

    def _build_catalog_overview_result(
        self,
        *,
        team_id: str,
        query: str,
        doc_sources: list[str],
        quoted_fact_lines: list[str],
        conflict_types: list[str],
        effective_as_of_date: str | None,
        is_bare_price: bool,
        pol: Any,
    ) -> DecisionResult | None:
        """Build grounded product line & retail price range overview from the catalog."""
        try:
            all_products = self.catalog.search_products(team_id, query="", limit=150)
        except Exception:
            all_products = []

        finished = [
            p for p in all_products
            if str(p.get("product_kind") or "finished_product") != "raw_material"
        ]
        if not finished:
            finished = list(all_products)

        canonical_order = ("KhaNest", "DTNest", "Chè Yến", "Okinawa / Thạch", "Baby Joy")
        grouped: dict[str, list[tuple[dict[str, Any], int]]] = {}
        sources = set(doc_sources)

        for p in finished:
            line = str(p.get("product_line") or p.get("category") or "Sản phẩm khác").strip() or "Sản phẩm khác"
            det = self.catalog.get_product_detail(team_id, str(p["id"]), as_of_date=effective_as_of_date)
            if p.get("source_ref"):
                sources.add(str(p["source_ref"]))
            retail_vnd = 0
            for pr_row in (det or {}).get("prices") or []:
                if str(pr_row.get("price_type", "")).lower() == "retail_vat":
                    retail_vnd = int(pr_row.get("amount_vnd", 0) or 0)
                    break
            if retail_vnd <= 0:
                for pr_row in (det or {}).get("prices") or []:
                    if "retail" in str(pr_row.get("price_type", "")).lower():
                        retail_vnd = int(pr_row.get("amount_vnd", 0) or 0)
                        break
            grouped.setdefault(line, []).append((p, retail_vnd))

        if not grouped:
            q_ascii_fb = strip_vietnamese_accents(query or "").lower()
            asks_b2b = any(k in q_ascii_fb for k in ("dich vu", "gia cong", "in logo", "oem", "si", "dai ly"))
            bullets_empty = [
                f"- Hiện {pol.brand_display_name} chưa tải đầy đủ bảng giá chi tiết cho phiên này.",
            ]
            if asks_b2b:
                bullets_empty.append(
                    f"- Dịch vụ gia công / in logo / mua sỉ & đại lý: vui lòng liên hệ PKD {pol.sales_hotline} để nhận báo giá theo số lượng."
                )
            reply_empty = "\n".join(
                [
                    f"Dạ anh/chị cho {pol.brand_display_name} hỏi mình đang quan tâm sản phẩm nào ạ?",
                    *bullets_empty,
                    f"Anh/chị có thể liên hệ nhanh PKD {pol.sales_hotline} để được báo giá chính xác nhé ạ.",
                ]
            )
            return DecisionResult(
                decision="ASK_CLARIFICATION",
                reason="catalog_overview_grounded",
                confidence=0.75,
                verified_facts=bullets_empty + quoted_fact_lines,
                missing_information=["tên sản phẩm hoặc dòng sản phẩm quan tâm"],
                clarification_question=reply_empty,
                source_refs=sorted(sources),
                controlled_fallback_reply=reply_empty,
                source_conflict_types=conflict_types,
            )

        ordered_lines = [ln for ln in canonical_order if ln in grouped] + [
            ln for ln in sorted(grouped.keys()) if ln not in canonical_order
        ]

        facts: list[str] = [f"Tổng quan danh mục sản phẩm {pol.brand_display_name} (giá bán lẻ đã VAT):"]
        bullets: list[str] = []
        for ln in ordered_lines:
            items = grouped[ln]
            priced = [(p, v) for p, v in items if v > 0]
            priced.sort(key=lambda x: x[1])
            rep_names = [
                str(p.get("name") or "").strip()
                for p, _ in (priced[:2] if priced else items[:2])
                if str(p.get("name") or "").strip()
            ]
            rep_text = ", ".join(rep_names)
            if priced:
                min_v = priced[0][1]
                max_v = priced[-1][1]
                price_range = f"{min_v:,}đ" if min_v == max_v else f"{min_v:,}đ – {max_v:,}đ"
                facts.append(f"Dòng {ln} ({len(items)} mã) — Giá bán lẻ xác minh: {price_range}. Tiêu biểu: {rep_text}")
                bullets.append(
                    f"- {ln} ({len(items)} mã): giá từ {price_range} (tiêu biểu: {rep_text})"
                    if not is_bare_price
                    else f"- {ln}: giá từ {price_range}"
                )
            else:
                facts.append(f"Dòng {ln} ({len(items)} mã) — Giá bán lẻ: liên hệ báo giá. Tiêu biểu: {rep_text}")
                bullets.append(
                    f"- {ln} ({len(items)} mã): liên hệ báo giá (tiêu biểu: {rep_text})"
                    if not is_bare_price
                    else f"- {ln}: liên hệ báo giá"
                )

        q_ascii = strip_vietnamese_accents(query or "").lower()
        asks_services = any(
            self._wb(k, q_ascii) for k in ("dich vu", "gia cong", "in logo", "oem", "si", "dai ly", "qua tang doanh nghiep")
        )
        if asks_services:
            svc_line = f"Dịch vụ mua sỉ / đại lý / gia công / in logo: vui lòng liên hệ PKD {pol.sales_hotline} để nhận báo giá theo số lượng."
            facts.append(svc_line)
            bullets.append(f"- {svc_line}")

        intro = (
            f"Dạ anh/chị đang hỏi giá sản phẩm nào ạ? {pol.brand_display_name} gửi nhanh khung giá bán lẻ (đã VAT) theo từng dòng để mình dễ chọn:"
            if is_bare_price
            else f"Dạ {pol.brand_display_name} xin gửi tổng quan các dòng sản phẩm và mức giá bán lẻ (đã VAT) hiện có:"
        )
        outro = (
            "Anh/chị nhắn tên sản phẩm hoặc dòng muốn xem để em báo giá chi tiết từng mã nhé ạ!"
        )
        return DecisionResult(
            decision="ANSWER",
            reason="catalog_overview_grounded",
            confidence=0.92,
            verified_facts=facts + quoted_fact_lines,
            source_refs=sorted(sources),
            controlled_fallback_reply="\n".join([intro, *bullets, outro]),
            source_conflict_types=conflict_types,
        )

    def _build_ctkm_overview_result(
        self,
        *,
        team_id: str,
        docs: list[Any],
        doc_sources: list[str],
        quoted_fact_lines: list[str],
        conflict_types: list[str],
        effective_as_of_date: str | None,
        promo_name: str,
        promo_vf: str,
        promo_vt: str,
        pol: Any,
    ) -> DecisionResult | None:
        """Build grounded overview of active CTKM promotions and rules without off-topic FAQ noise."""
        try:
            all_products = self.catalog.search_products(team_id, query="", limit=150)
        except Exception:
            all_products = []

        seen_promos: set[tuple[str, str]] = set()
        promo_facts: list[str] = []
        promo_bullets: list[str] = []
        proactive_promos: list[dict[str, Any]] = []
        sources = set(doc_sources)

        for p in all_products:
            det = self.catalog.get_product_detail(team_id, str(p["id"]), as_of_date=effective_as_of_date)
            for pr in (det or {}).get("active_promotions") or []:
                title = str(pr.get("title") or "").strip()
                cond = str(pr.get("conditions") or pr.get("description") or "").strip()
                vf = str(pr.get("valid_from") or promo_vf)
                vt = str(pr.get("valid_to") or promo_vt)
                key = (title.lower(), cond.lower())
                if not title or key in seen_promos:
                    continue
                seen_promos.add(key)
                if pr.get("source_ref"):
                    sources.add(str(pr["source_ref"]))
                pname = str(p.get("name") or "").strip()
                psku = str(p.get("sku") or "").strip()
                label = f"{pname} ({psku})" if psku else pname
                promo_facts.append(
                    f"Khuyến mãi còn hiệu lực: {label} — {title} — {cond} ({vf} đến {vt})"
                )
                promo_bullets.append(f"- {label}: {cond} ({title})")
                proactive_promos.append(pr)

        # Also extract relevant CTKM RAG snippets, strictly dropping shipping/privacy chunks
        ctkm_re = re.compile(r"(?:ctkm|khuyen mai|mua\s+\d+(?:\s+\w+){0,3}\s+tang\s+\d+)")
        rag_ctkm_facts: list[str] = []
        for d in docs or []:
            txt = str(getattr(d, "page_content", "") or "").strip()
            if not txt:
                continue
            if self._is_off_topic_rag_chunk(txt, allow_ship=False, allow_privacy=False):
                continue
            t_ascii = strip_vietnamese_accents(txt).lower()
            if ctkm_re.search(t_ascii):
                rag_ctkm_facts.append(txt[:900])

        vf_dmy = self._format_dmy(promo_vf)
        vt_dmy = self._format_dmy(promo_vt)
        rules_fact = (
            f"Điều kiện áp dụng {promo_name} ({vf_dmy} – {vt_dmy}): "
            "chỉ áp dụng cùng mã hàng, không cộng dồn khác mã; hiện chưa có chương trình thẻ thành viên."
        )

        if not promo_facts and not rag_ctkm_facts:
            no_promo_reply = (
                f"Dạ hiện trong danh mục đã xác minh chưa ghi nhận chương trình khuyến mãi đang mở riêng lẻ. "
                f"Theo thông tin {promo_name} ({vf_dmy} – {vt_dmy}), ưu đãi chỉ áp dụng cùng mã hàng, không cộng dồn khác mã và hiện chưa có thẻ thành viên. "
                f"Anh/chị vui lòng nhắn tên sản phẩm quan tâm hoặc liên hệ PKD {pol.sales_hotline} để được kiểm tra ưu đãi chính xác nhé ạ."
            )
            return DecisionResult(
                decision="PARTIAL_ANSWER",
                reason="ctkm_overview_grounded",
                confidence=0.65,
                verified_facts=[rules_fact] + quoted_fact_lines,
                missing_information=["chi tiết CTKM đang áp dụng cho từng mã"],
                source_refs=sorted(sources),
                controlled_fallback_reply=no_promo_reply,
                source_conflict_types=conflict_types,
            )

        reply_lines = [
            f"Dạ {pol.brand_display_name} xin gửi thông tin {promo_name} hiện đang áp dụng ({vf_dmy} – {vt_dmy}):",
        ]
        if promo_bullets:
            reply_lines.extend(promo_bullets[:6])
            if len(promo_bullets) > 6:
                reply_lines.append(f"- (Và {len(promo_bullets) - 6} mã khác trong {promo_name}; anh/chị nhắn mã cụ thể em kiểm tra ngay ạ.)")
        else:
            reply_lines.append(f"- {rag_ctkm_facts[0][:300]}")
        reply_lines.append("- Điều kiện chung: áp dụng cùng mã hàng, không cộng dồn khác mã; hiện chưa có thẻ thành viên.")
        reply_lines.append(
            f"Anh/chị cần kiểm tra ưu đãi theo đúng số lượng hoặc mã sản phẩm nào thì nhắn em, hoặc liên hệ PKD {pol.sales_hotline} ạ!"
        )
        return DecisionResult(
            decision="ANSWER",
            reason="ctkm_overview_grounded",
            confidence=0.92,
            verified_facts=[*promo_facts, rules_fact, *rag_ctkm_facts[:2], *quoted_fact_lines],
            source_refs=sorted(sources),
            proactive_promotions=proactive_promos[:6],
            controlled_fallback_reply="\n".join(reply_lines),
            source_conflict_types=conflict_types,
        )

    def _build_safety_first_recommendation(
        self,
        *,
        team_id: str,
        query: str,
        merged_needs: dict[str, Any],
        pu_res: ProductUnderstandingResult | None,
        docs: list[Any],
        doc_sources: list[str],
        quoted_fact_lines: list[str],
        conflict_types: list[str],
        effective_as_of_date: str | None,
        query_date_outside_promo: bool,
        should_attach_freeship: bool,
        freeship_policy_fact: str,
        pol: Any,
    ) -> DecisionResult | None:
        """Select 2-3 verified products enforcing hard safety constraints (diabetes, <12m, pregnancy)."""
        health = {str(h).lower() for h in (merged_needs.get("health_constraints") or [])}
        aud_tags = {str(a).lower() for a in (merged_needs.get("audience_tags") or [])}
        sugar_pref = str(merged_needs.get("sugar_preference") or "").lower()
        recipient = str(merged_needs.get("recipient") or "").lower()
        occasion = str(merged_needs.get("occasion") or "").lower()
        budget_max = merged_needs.get("budget_max")
        budget_min = merged_needs.get("budget_min")
        pkg_pref = str(merged_needs.get("package_preference") or "").lower()

        is_under_12m = (
            "under_12m" in health
            or "duoi_12_thang" in aud_tags
            or self._is_under_12m_infant_query(strip_vietnamese_accents(query or "").lower())
        )
        if is_under_12m:
            msg = (
                f"Dạ các dòng yến trẻ em của {pol.brand_display_name} chỉ phù hợp cho trẻ từ 1 tuổi (12 tháng) trở lên; "
                "KHÔNG khuyến nghị sử dụng cho trẻ dưới 12 tháng tuổi ạ. "
                f"Anh/chị vui lòng tham khảo ý kiến bác sĩ nhi khoa hoặc liên hệ CSKH {pol.inspection_privacy_hotline} để được hỗ trợ thêm nhé ạ."
            )
            under_12m_facts = [msg]
            if "rong nho" in strip_vietnamese_accents(query or "").lower():
                msg = f"{msg}\n\n{self._RONG_NHO_USAGE_WARNING}"
                under_12m_facts.append(self._RONG_NHO_USAGE_WARNING)
            return DecisionResult(
                decision="ANSWER",
                reason="under_12m_safety_guard",
                confidence=0.95,
                verified_facts=under_12m_facts + quoted_fact_lines,
                source_refs=doc_sources,
                controlled_fallback_reply=msg,
                source_conflict_types=conflict_types,
            )

        need_sugar_free = (
            "diabetes" in health
            or "tieu_duong" in aud_tags
            or sugar_pref == "no_sugar"
            or "tieu duong" in recipient
        )
        need_pregnancy = "pregnancy" in health or "ba_bau" in aud_tags or "mang thai" in recipient
        need_recovery = (
            "recovery" in health
            or "recovery" in aud_tags
            or any(kw in strip_vietnamese_accents(query or "").lower() for kw in pol.recovery_keywords)
        )
        need_gift = occasion == "gift" or "qua bieu" in strip_vietnamese_accents(query or "").lower() or "qua tet" in strip_vietnamese_accents(query or "").lower()
        need_kids = "tre_em" in aud_tags or "kids" in aud_tags

        try:
            raw_products = self.catalog.search_products(team_id, query="", limit=150)
        except Exception:
            raw_products = []
        if not raw_products:
            return None

        enriched: list[tuple[ProductCandidate, dict[str, Any], int]] = []
        for p in raw_products:
            det = self.catalog.get_product_detail(
                team_id, str(p["id"]), as_of_date=effective_as_of_date
            )
            if not det:
                continue
            attrs = dict(det.get("attributes") or p.get("attributes") or {})
            if isinstance(attrs, list):
                attrs = {str(a.get("attr_key")): str(a.get("attr_value")) for a in attrs if isinstance(a, dict)}
            retail_vnd = 0
            for pr_row in det.get("prices") or []:
                if str(pr_row.get("price_type", "")).lower() == "retail_vat":
                    retail_vnd = int(pr_row.get("amount_vnd", 0) or 0)
                    break
            if retail_vnd <= 0 and (det.get("prices") or []):
                retail_vnd = int(det["prices"][0].get("amount_vnd", 0) or 0)
            cand = ProductCandidate(
                product_id=str(p["id"]),
                sku=(str(p["sku"]) if p.get("sku") else None),
                name=str(p.get("name") or ""),
                category=str(p.get("category") or ""),
                product_kind=str(p.get("product_kind") or "finished_product"),
                product_line=str(p.get("product_line") or ""),
                spec_unit=str(p.get("spec_unit") or ""),
                description=str(p.get("description") or ""),
                source_ref=str(p.get("source_ref") or ""),
                verification_status=str(p.get("verification_status") or "verified"),
                attributes={str(k): str(v) for k, v in attrs.items()},
            )
            enriched.append((cand, det, retail_vnd))

        safe_pool: list[tuple[ProductCandidate, dict[str, Any], int]] = []
        wants_raw = bool(pu_res is not None and pu_res.entities.product_kind_hint == "raw_material")
        for cand, det, retail_vnd in enriched:
            if cand.product_kind == "raw_material" and not wants_raw:
                continue
            name_ascii = strip_vietnamese_accents(cand.name).lower()
            desc_ascii = strip_vietnamese_accents(cand.description).lower()
            attr_sugar = str(cand.attributes.get("sugar_free", "")).lower()
            is_sugar_free = (
                attr_sugar in {"true", "1", "yes"}
                or "khong duong" in name_ascii
                or "khong duong" in desc_ascii
                or "duong an kieng" in name_ascii
                or "duong an kieng" in desc_ascii
                or "isomalt" in desc_ascii
                or "erythritol" in desc_ascii
            )
            if need_sugar_free and not is_sugar_free:
                continue
            if need_kids and "tre em" not in name_ascii and "kids" not in name_ascii and "baby" not in name_ascii and "tre_em" not in str(cand.attributes.get("target_audience", "")).lower():
                continue
            safe_pool.append((cand, det, retail_vnd))

        if not safe_pool:
            return None

        strict_hits: list[tuple[float, ProductCandidate, dict[str, Any], int]] = []
        relaxed_hits: list[tuple[float, ProductCandidate, dict[str, Any], int]] = []
        recovery_skus = set(pol.recovery_recommended_skus)

        for cand, det, retail_vnd in safe_pool:
            name_ascii = strip_vietnamese_accents(cand.name).lower()
            attr_gift = str(cand.attributes.get("gift_worthy", "")).lower() in {"true", "1", "yes"}
            is_gift_item = attr_gift or "hop qua" in name_ascii or "qua tet" in name_ascii
            score = 0.0
            soft_miss = False

            if need_gift:
                if is_gift_item:
                    score += 3.0
                else:
                    soft_miss = True
            if pkg_pref and pkg_pref in strip_vietnamese_accents(f"{cand.name} {cand.spec_unit}").lower():
                score += 1.5
            if need_recovery and cand.sku and cand.sku.upper() in recovery_skus:
                score += 2.5
            if need_pregnancy and cand.product_kind == "finished_product":
                score += 1.0
            if budget_max is not None and retail_vnd > 0:
                if retail_vnd <= int(budget_max):
                    score += 2.0
                else:
                    soft_miss = True
                    delta_ratio = (retail_vnd - int(budget_max)) / max(int(budget_max), 1)
                    score -= min(delta_ratio, 3.0)
            if budget_min is not None and retail_vnd > 0 and retail_vnd < int(budget_min):
                soft_miss = True
                score -= 0.5
            if retail_vnd > 0:
                score += 0.2

            if soft_miss:
                relaxed_hits.append((score, cand, det, retail_vnd))
            else:
                strict_hits.append((score, cand, det, retail_vnd))

        used_relaxed = False
        if strict_hits:
            chosen_pool = sorted(strict_hits, key=lambda x: x[0], reverse=True)[:3]
        else:
            used_relaxed = True
            chosen_pool = sorted(relaxed_hits, key=lambda x: x[0], reverse=True)[:3]

        if not chosen_pool:
            return None

        facts: list[str] = list(quoted_fact_lines)
        if should_attach_freeship:
            facts.append(freeship_policy_fact)
        if need_sugar_free:
            facts.append(
                "Lưu ý an toàn đường huyết: Chỉ lọc sản phẩm không đường/đường ăn kiêng. "
                "Hiện chưa có số liệu chỉ số đường huyết (GI) công bố chính thức nên không cam kết y khoa tuyệt đối; "
                "anh/chị nên tham khảo ý kiến bác sĩ trước khi dùng thường xuyên."
            )
        if need_pregnancy:
            facts.append(
                "Lưu ý thai kỳ: Mẹ bầu nên tham khảo ý kiến bác sĩ sản khoa trước khi bổ sung thực phẩm dinh dưỡng."
            )
        if used_relaxed:
            relax_reasons: list[str] = []
            if budget_max is not None:
                relax_reasons.append(f"ngân sách ≤ {int(budget_max):,}đ")
            if need_gift:
                relax_reasons.append("dạng hộp quà")
            relax_note = ", ".join(relax_reasons) or "tiêu chí đóng gói/giá"
            facts.append(
                f"Lưu ý nới lỏng tiêu chí mềm: Hiện chưa có sản phẩm khớp tuyệt đối {relax_note} "
                "(các ràng buộc an toàn sức khỏe vẫn được giữ nghiêm ngặt). "
                "Dưới đây là các lựa chọn đã xác minh gần nhất kèm mức giá thực tế."
            )

        rec_prods: list[ProductCandidate] = []
        proactive_promos: list[dict[str, Any]] = []
        rec_sources = set(doc_sources)
        bullets: list[str] = []

        for _score, cand, det, retail_vnd in chosen_pool:
            cand.score = round(_score, 2)
            rec_prods.append(cand)
            if cand.source_ref:
                rec_sources.add(cand.source_ref)
            facts.append(
                f"Sản phẩm: {cand.name} (SKU: {cand.sku or 'Chưa có'}, Quy cách: {cand.spec_unit or 'Chưa rõ'})"
            )
            for p_row in (det.get("prices") or [])[:3]:
                facts.append(f"{cand.name} — {self._format_price_fact(p_row)}")
            ex_vat_r = self._extract_ex_vat_price(cand.sku, docs, retail_vnd, query=query)
            if ex_vat_r is not None:
                facts.append(f"{cand.name} ({cand.sku or 'N/A'}) — Giá chưa VAT: {ex_vat_r:,}đ")
            promo_bit = ""
            if not query_date_outside_promo:
                for pr in (det.get("active_promotions") or [])[:1]:
                    facts.append(
                        f"Khuyến mãi còn hiệu lực: {cand.name} — {pr['title']} — {pr['conditions']} ({pr['valid_from']} đến {pr['valid_to']})"
                    )
                    proactive_promos.append(pr)
                    promo_bit = f" | Ưu đãi: {pr['title']}"
            price_txt = f"{retail_vnd:,}đ" if retail_vnd > 0 else "liên hệ báo giá"
            bullets.append(f"- {cand.name} ({cand.spec_unit or 'chuẩn'}): {price_txt}{promo_bit}")

        intro = (
            f"Dạ hiện {pol.brand_display_name} chưa có mẫu khớp hoàn toàn ngân sách/quy cách anh/chị mong muốn "
            "(em vẫn giữ nghiêm ngặt tiêu chí an toàn nếu có). "
            "Em gợi ý các lựa chọn đã xác minh gần nhất ạ:"
            if used_relaxed
            else f"Dạ dựa trên nhu cầu của anh/chị, {pol.brand_display_name} gợi ý {len(bullets)} lựa chọn phù hợp nhất ạ:"
        )
        outro = (
            "Anh/chị ưng mẫu nào để em báo chi tiết hoặc kết nối nhân viên hỗ trợ thêm ạ?"
            if used_relaxed
            else "Anh/chị đang nghiêng về mẫu nào để em kiểm tra thêm ưu đãi/phí giao hàng cho mình ạ?"
        )
        fallback_reply = "\n".join([intro, *bullets, outro])
        return DecisionResult(
            decision="ANSWER",
            reason="safety_relaxed_fallback" if used_relaxed else "targeted_recommendation",
            confidence=0.86 if not used_relaxed else 0.78,
            matched_product=None,
            verified_facts=facts,
            source_refs=sorted(rec_sources),
            proactive_promotions=proactive_promos,
            controlled_fallback_reply=fallback_reply,
            recommended_products=rec_prods,
            consultation_mode="safety_relaxed_fallback" if used_relaxed else "targeted_recommend",
            source_conflict_types=conflict_types,
        )

    def _build_order_slot_filling_result(
        self,
        *,
        team_id: str,
        active_draft: dict[str, Any],
        draft_validation_notes: list[str] | None,
        doc_sources: list[str],
        quoted_fact_lines: list[str],
        conflict_types: list[str],
        effective_as_of_date: str | None,
        query_date_outside_promo: bool,
        pol: Any,
    ) -> DecisionResult:
        """Return grounded ANSWER for Turn 4/5 order slot-filling without falling back to handoff."""
        payload = (
            active_draft.get("payload")
            if isinstance(active_draft.get("payload"), dict)
            else {}
        )
        product_id = str(payload.get("product_id") or "").strip()
        product_name = str(payload.get("product_name") or "").strip()
        sku = str(payload.get("sku") or "").strip()
        qty = int(payload.get("quantity", 0) or 0)
        unit_price = int(payload.get("unit_price", 0) or 0)
        subtotal = int(payload.get("subtotal", 0) or (qty * unit_price if qty > 0 and unit_price > 0 else 0))
        gift_qty = int(payload.get("gift_quantity", 0) or 0)
        discount = int(payload.get("discount", 0) or 0)
        shipping_fee = int(payload.get("shipping_fee", 0) or 0)
        total_amount = int(
            payload.get("total_amount", 0)
            or (max(0, subtotal - discount + shipping_fee) if subtotal > 0 else 0)
        )
        customer_name = str(payload.get("customer_name") or "").strip()
        phone = str(payload.get("phone") or "").strip()
        address = str(payload.get("address") or "").strip()
        addr_comp = payload.get("address_components") if isinstance(payload.get("address_components"), dict) else {}
        province = str(addr_comp.get("province") or "").strip()
        payment_method = str(payload.get("payment_method") or "").strip()

        # Infer friendly retail unit label (chén / hộp / hũ / lốc / thố / gói)
        pname_ascii = strip_vietnamese_accents(product_name).lower()
        sku_u = sku.upper()
        if sku_u in {"CYNV", "CYRN"} or ("che yen" in pname_ascii and "hop" not in pname_ascii):
            unit_label = "chén"
        elif sku_u in {"CYH2", "CYH4", "HCYTT"} or "hop" in pname_ascii:
            unit_label = "hộp"
        elif "loc" in pname_ascii:
            unit_label = "lốc"
        elif "tho" in pname_ascii:
            unit_label = "thố"
        elif "khay" in pname_ascii:
            unit_label = "khay"
        elif "goi" in pname_ascii or "tui" in pname_ascii:
            unit_label = "gói"
        else:
            unit_label = "hũ"

        # Active CTKM from catalog (if product_id exists) or promo_summary in RAG-only mode
        promo_lines: list[str] = []
        proactive_promos: list[dict[str, Any]] = []
        if not query_date_outside_promo and product_id:
            try:
                cat_promos = self.catalog.get_active_promotions(
                    team_id, product_id=product_id, as_of_date=effective_as_of_date
                )
            except Exception:
                cat_promos = []
            for pr in cat_promos:
                title = str(pr.get("title") or "").strip()
                cond = str(pr.get("conditions") or pr.get("description") or "").strip()
                if cond:
                    promo_lines.append(cond)
                    proactive_promos.append(pr)
                elif title:
                    promo_lines.append(title)
                    proactive_promos.append(pr)
        if not promo_lines and payload.get("promo_summary"):
            promo_lines.append(str(payload["promo_summary"]).strip())

        facts: list[str] = ["Trạng thái đơn hàng nháp đang thu thập thông tin:"]
        if product_name:
            sku_part = f" (SKU: {sku})" if sku else ""
            facts.append(f"Sản phẩm: {product_name}{sku_part}")
        if unit_price > 0:
            facts.append(f"Đơn giá xác minh: {unit_price:,}đ/{unit_label}")
        if qty > 0:
            facts.append(f"Số lượng đặt: {qty} {unit_label}")
        if subtotal > 0:
            facts.append(f"Tạm tính: {subtotal:,}đ")
        if gift_qty > 0:
            facts.append(f"Quà tặng CTKM: {gift_qty} {unit_label} (tổng thực nhận {qty + gift_qty} {unit_label})")
        if total_amount > 0:
            facts.append(f"Tổng tiền thanh toán dự kiến: {total_amount:,}đ")
        if customer_name:
            facts.append(f"Người nhận: {customer_name}")
        if phone:
            facts.append(f"Số điện thoại: {phone}")
        if address:
            facts.append(f"Địa chỉ giao hàng: {address}")
        elif province:
            facts.append(f"Tỉnh/TP đã ghi nhận (chưa đủ chi tiết): {province}")
        if payment_method:
            facts.append(f"Hình thức thanh toán: {payment_method}")

        amount_for_fs = total_amount or subtotal
        is_freeship = amount_for_fs >= pol.retail_freeship_min_vnd
        if is_freeship:
            facts.append(
                f"Chính sách Freeship {pol.brand_display_name}: đơn hàng bán lẻ từ {pol.retail_freeship_min_vnd:,}đ "
                f"trở lên ĐƯỢC Freeship toàn quốc (đơn hiện tại {amount_for_fs:,}đ)."
            )
        else:
            facts.append(
                f"Chính sách Freeship {pol.brand_display_name}: đơn hàng bán lẻ từ {pol.retail_freeship_min_vnd:,}đ "
                f"trở lên hoặc từ {pol.retail_freeship_min_packs:02d} Lốc/Khay/Hộp quà trở lên ĐƯỢC Freeship toàn quốc."
            )

        for p_txt in promo_lines[:2]:
            facts.append(f"Khuyến mãi còn hiệu lực: {p_txt}")

        near_promo_tip = ""
        if promo_lines and qty > 0:
            for p_txt in promo_lines:
                p_ascii = strip_vietnamese_accents(p_txt).lower()
                m_btg = re.search(r"\bmua\s+(\d+)\s+tang\s+(\d+)\b", p_ascii)
                if m_btg:
                    buy_n = int(m_btg.group(1))
                    gift_m = int(m_btg.group(2))
                    if buy_n > 0 and gift_m > 0:
                        rem = qty % buy_n
                        need_more = buy_n - rem if rem > 0 else 0
                        if 0 < need_more <= 3:
                            near_promo_tip = (
                                f"Gợi ý ưu đãi: hiện có chương trình Mua {buy_n} tặng {gift_m} cùng mã — "
                                f"anh/chị mua thêm {need_more} {unit_label} nữa sẽ được tặng thêm {gift_m} {unit_label} cùng mã ạ."
                            )
                            facts.append(near_promo_tip)
                            break

        for note in draft_validation_notes or []:
            clean_note = str(note or "").strip()
            if clean_note:
                facts.append(f"Lưu ý kiểm tra thông tin: {clean_note}")

        facts.extend(quoted_fact_lines)

        # Build concise, natural deterministic reply confirming recorded slots & asking ONLY missing ones
        summary_bits: list[str] = []
        if product_name and qty > 0:
            amt_txt = f" = {total_amount:,}đ" if total_amount > 0 else ""
            gift_txt = (
                f" (tặng {gift_qty} {unit_label}, tổng nhận {qty + gift_qty} {unit_label})"
                if gift_qty > 0
                else ""
            )
            fs_txt = " — ĐƯỢC Freeship toàn quốc" if is_freeship else ""
            summary_bits.append(f"{product_name} x {qty} {unit_label}{amt_txt}{gift_txt}{fs_txt}")
        elif product_name:
            price_txt = f" ({unit_price:,}đ/{unit_label} đã VAT)" if unit_price > 0 else ""
            summary_bits.append(f"Sản phẩm: {product_name}{price_txt}")
        if customer_name:
            summary_bits.append(f"Người nhận: {customer_name}")
        if phone:
            summary_bits.append(f"SĐT: {phone}")
        if address:
            summary_bits.append(f"Địa chỉ: {address}")
        elif province:
            summary_bits.append(f"Khu vực: {province} (chưa đủ địa chỉ chi tiết)")
        if payment_method:
            summary_bits.append(f"Thanh toán: {payment_method}")

        missing_prompts: list[str] = []
        if not product_name:
            missing_prompts.append("tên sản phẩm muốn mua")
        if qty <= 0:
            missing_prompts.append("số lượng")
        if not customer_name:
            missing_prompts.append("tên người nhận")
        if not phone:
            missing_prompts.append("số điện thoại")
        if not address:
            if province:
                missing_prompts.append(
                    f"địa chỉ giao hàng chi tiết (số nhà/đường/thôn, phường/xã, quận/huyện tại {province})"
                )
            else:
                missing_prompts.append(
                    "địa chỉ giao hàng chi tiết (số nhà/đường/thôn, phường/xã, quận/huyện, tỉnh/TP)"
                )
        if not payment_method:
            missing_prompts.append("hình thức thanh toán (COD / chuyển khoản / tiền mặt)")

        reply_lines: list[str] = []
        if summary_bits:
            reply_lines.append("Dạ em đã ghi nhận thông tin đơn hàng của anh/chị:")
            for bit in summary_bits:
                reply_lines.append(f"- {bit}")
        else:
            reply_lines.append("Dạ em đang tiếp nhận thông tin đặt hàng của anh/chị ạ.")

        if near_promo_tip:
            reply_lines.append(near_promo_tip)
        elif qty == 0 and promo_lines:
            reply_lines.append(f"Ưu đãi hiện hành: {promo_lines[0]}.")

        if missing_prompts:
            if len(missing_prompts) == 1:
                reply_lines.append(
                    f"Anh/chị bổ sung giúp em {missing_prompts[0]} để em hoàn tất đơn hàng nhé ạ."
                )
            else:
                joined_missing = ", ".join(missing_prompts[:-1]) + f" và {missing_prompts[-1]}"
                reply_lines.append(
                    f"Anh/chị bổ sung giúp em {joined_missing} để em hoàn tất đơn hàng nhé ạ."
                )
        else:
            reply_lines.append(
                "Thông tin đơn hàng đã đầy đủ. Anh/chị kiểm tra lại và xác nhận giúp em để em chốt đơn nhé ạ!"
            )

        return DecisionResult(
            decision="ANSWER",
            reason="order_slot_filling_in_progress",
            confidence=0.95,
            matched_product=None,
            verified_facts=facts,
            missing_information=missing_prompts,
            source_refs=doc_sources or ["order_draft"],
            proactive_promotions=proactive_promos,
            computed_breakdown=None,
            source_conflict_types=conflict_types,
            controlled_fallback_reply="\n".join(reply_lines),
        )

    @staticmethod
    def validate_llm_reply(
        reply: str,
        decision: DecisionResult,
        *,
        query: str = "",
    ) -> tuple[bool, str]:
        """Guardrail blocking fabricated prices, promos, conflicts, unit mix-ups, or language mismatch."""
        res = ResponseGuardrail.validate(reply, decision, query=query)
        return res.is_safe, res.final_reply
