"""Google Sheets & Webhook order sink implementations and LangChain order tool."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import re
import threading
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any

import requests
from langchain_core.tools import BaseTool, tool

from app.config import Settings
from app.services.providers.order_sink import (
    OrderDeliveryResult,
    OrderSink,
    OrderSinkCapabilities,
)
from app.services.validators import validate_address, validate_phone_number

logger = logging.getLogger(__name__)


_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_HANDOFF_ID_RE = re.compile(r"\b(HO-\d{8}-[A-Z0-9]+)\b", flags=re.IGNORECASE)

ORDER_SHEET_HEADERS = [
    "Thời gian",
    "Họ tên",
    "Số điện thoại",
    "Địa chỉ",
    "Sản phẩm",
    "Số lượng",
    "Tổng tiền",
    "Phương thức thanh toán",
    "Trạng thái",
    "MaDonHang",
    "Kênh",
    "Nhân viên xử lý",
    "Thời gian cập nhật",
    "Ghi chú / Lý do hủy",
]

ORDER_STATUS_OPTIONS = [
    "Mới",
    "Chờ duyệt",
    "Đang xử lý",
    "Đã duyệt",
    "Đang giao",
    "Hoàn thành",
    "Đã hủy",
]

SUPPORT_STATUS_OPTIONS = [
    "Chờ xử lý",
    "Đang xử lý",
    "Đã xử lý",
]

DEFAULT_STAFF_DIRECTORY_OPTIONS = [
    "NV CSKH",
    "NV Kinh Doanh",
    "NV Kho Vận",
    "NV Thu Ngân",
]

_PROTECTED_RANGE_MARKER = "[DT-GUARD]"


def _normalize_header(h: str) -> str:
    """Strip Vietnamese accents, lowercase, and collapse whitespace for header matching."""
    text = str(h or "").strip()
    if not text:
        return ""
    text = text.replace("đ", "d").replace("Đ", "D")
    decomposed = unicodedata.normalize("NFD", text)
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return " ".join(stripped.lower().split())


_ORDER_HEADER_ALIASES: dict[str, set[str]] = {
    "timestamp": {"thoi gian", "timestamp", "ngay tao"},
    "customer_name": {"ten khach hang", "khach hang", "ho ten", "nguoi nhan"},
    "phone_number": {"sdt", "so dien thoai", "dien thoai"},
    "address": {"dia chi", "dia chi giao hang"},
    "product_name": {"san pham", "ten san pham"},
    "quantity": {"so luong", "sl"},
    "total_amount": {"tong tien", "tong thanh toan", "thanh tien"},
    "payment_method": {"hinh thuc thanh toan", "phuong thuc thanh toan", "thanh toan"},
    "status": {"trang thai"},
    "order_id": {"madonhang", "ma don hang", "order_id"},
    "channel": {"kenh", "channel"},
    "staff_name": {"nhan vien xu ly", "nhan vien", "nguoi xu ly"},
    "updated_at": {"thoi gian cap nhat", "cap nhat luc", "updated_at"},
    "note": {"ghi chu / ly do huy", "ghi chu", "ly do huy", "note"},
}

_ORDER_FIELD_HEADERS: dict[str, str] = {
    "timestamp": ORDER_SHEET_HEADERS[0],
    "customer_name": ORDER_SHEET_HEADERS[1],
    "phone_number": ORDER_SHEET_HEADERS[2],
    "address": ORDER_SHEET_HEADERS[3],
    "product_name": ORDER_SHEET_HEADERS[4],
    "quantity": ORDER_SHEET_HEADERS[5],
    "total_amount": ORDER_SHEET_HEADERS[6],
    "payment_method": ORDER_SHEET_HEADERS[7],
    "status": ORDER_SHEET_HEADERS[8],
    "order_id": ORDER_SHEET_HEADERS[9],
    "channel": ORDER_SHEET_HEADERS[10],
    "staff_name": ORDER_SHEET_HEADERS[11],
    "updated_at": ORDER_SHEET_HEADERS[12],
    "note": ORDER_SHEET_HEADERS[13],
}


def parse_staff_psid_names(raw: str) -> dict[str, str]:
    """Parse STAFF_PSID_NAMES from JSON object or 'psid:Name,psid2:Name2' string."""
    cleaned = (raw or "").strip()
    if not cleaned:
        return {}
    if cleaned.startswith("{"):
        try:
            parsed = json.loads(cleaned)
            if isinstance(parsed, dict):
                return {
                    str(k).strip(): str(v).strip()
                    for k, v in parsed.items()
                    if str(k).strip() and str(v).strip()
                }
        except json.JSONDecodeError:
            pass
    mapping: dict[str, str] = {}
    for entry in cleaned.split(","):
        if ":" not in entry:
            continue
        k, v = entry.split(":", 1)
        if k.strip() and v.strip():
            mapping[k.strip()] = v.strip()
    return mapping


def resolve_staff_display_name(settings: Settings, staff_psid: str) -> str:
    """Resolve human-friendly display name for a staff PSID, falling back to 'fb_staff:<PSID>'."""
    psid = str(staff_psid or "").strip()
    mapping = parse_staff_psid_names(getattr(settings, "staff_psid_names", ""))
    if psid in mapping:
        return mapping[psid]
    return f"fb_staff:{psid}" if psid else "staff"


def resolve_staff_directory_options(settings: Settings) -> list[str]:
    """Build de-duplicated list of staff names for Google Sheet dropdown validation."""
    items: list[str] = []
    seen: set[str] = set()
    raw_dir = str(getattr(settings, "staff_directory_names", "") or "")
    for part in raw_dir.split(","):
        name = part.strip()
        if name and name.lower() not in seen:
            seen.add(name.lower())
            items.append(name)
    for name in parse_staff_psid_names(getattr(settings, "staff_psid_names", "")).values():
        if name and name.lower() not in seen:
            seen.add(name.lower())
            items.append(name)
    return items or list(DEFAULT_STAFF_DIRECTORY_OPTIONS)


def _infer_channel_label(conversation_id: str, explicit_channel: str = "") -> str:
    """Resolve human-friendly channel label for Google Sheet rows."""
    cleaned = (explicit_channel or "").strip()
    if cleaned:
        return cleaned
    cid = (conversation_id or "").strip().lower()
    if cid.startswith("fb:"):
        return "Messenger"
    if cid.startswith("wconv") or cid.startswith("widget"):
        return "Web Widget"
    return "API"


def _extract_handoff_id(text: str) -> str:
    """Extract canonical uppercase HO-YYYYMMDD-XXXXXXXX ID from text if present."""
    if not text:
        return ""
    match = _HANDOFF_ID_RE.search(text)
    return match.group(1).upper() if match else ""


def _sanitize_sheet_cell(value: Any) -> str:
    """Neutralize spreadsheet formula-injection prefixes on untrusted string values."""
    text = str(value if value is not None else "").strip()
    if text and text[0] in _FORMULA_PREFIXES:
        return f"'{text}"
    return text


def _is_retryable_sink_error(exc: BaseException) -> bool:
    msg = str(exc).lower()
    if any(tok in msg for tok in ("401", "403", "404", "invalid", "permission", "worksheetnotfound", "not found")):
        return False
    return True


class GoogleSheetOrderSink(OrderSink):
    """Google Sheets order sink preserving 9 legacy columns and adding column 10 MaDonHang."""

    ORDER_ID_HEADER = "MaDonHang"

    def __init__(self, *, sheet_id: str, credentials_path: str = "", credentials_json: str = "") -> None:
        self._sheet_id = sheet_id
        self._credentials_path = credentials_path
        self._credentials_json = credentials_json
        self._caps = OrderSinkCapabilities(
            provider_name="google_sheet",
            destination_name="google_sheet",
            is_paid=False,
            requires_network=True,
            supports_idempotency=True,
            supports_lookup=True,
            notes="Preserves 9 existing columns and uses column 10 MaDonHang for order_id lookup.",
        )

    @property
    def capabilities(self) -> OrderSinkCapabilities:
        return self._caps

    def _open_worksheet(self) -> tuple[Any, str | None]:
        import gspread

        if self._credentials_json.strip() and self._sheet_id:
            cred_dict = parse_google_credentials_json(self._credentials_json)
            gc = gspread.service_account_from_dict(cred_dict)
        else:
            cred_file = Path(self._credentials_path)
            if not self._sheet_id or not cred_file.exists():
                return None, "Thiếu GOOGLE_SHEET_ID hoặc credentials.json."
            gc = gspread.service_account(filename=str(cred_file))
        sh = gc.open_by_key(self._sheet_id)
        try:
            ws = sh.worksheet("DonHang")
            return ws, None
        except gspread.exceptions.WorksheetNotFound:
            available = [s.title for s in sh.worksheets()]
            return None, f"Không tìm thấy tab 'DonHang' (các tab hiện có: {', '.join(available)})."

    def _resolve_order_columns(
        self,
        worksheet: Any,
        *,
        add_missing: bool = False,
        include_extended: bool = False,
    ) -> dict[str, int] | None:
        """Map canonical order fields to 1-based column indices from Row 1 headers."""
        if not hasattr(worksheet, "row_values"):
            return None
        try:
            raw_headers = worksheet.row_values(1)
        except Exception:
            return None
        if not raw_headers:
            return None

        headers = [str(h).strip() for h in raw_headers]
        while headers and not headers[-1]:
            headers.pop()
        if not headers:
            return None

        col_map: dict[str, int] = {}
        for idx, name in enumerate(headers, start=1):
            norm = _normalize_header(name)
            for field, aliases in _ORDER_HEADER_ALIASES.items():
                if norm in aliases and field not in col_map:
                    col_map[field] = idx
                    break

        if not col_map:
            return None

        if add_missing and hasattr(worksheet, "update_cell"):
            required_fields: list[str] = ["payment_method", "order_id"]
            if include_extended:
                required_fields.extend(["channel", "staff_name", "updated_at", "note"])
            next_col = len(headers) + 1
            for field in required_fields:
                if field in col_map:
                    continue
                header_label = _ORDER_FIELD_HEADERS[field]
                try:
                    worksheet.update_cell(1, next_col, header_label)
                    col_map[field] = next_col
                    headers.append(header_label)
                    next_col += 1
                except Exception as exc:
                    logger.warning(
                        "Could not add %s header at column %s: %s",
                        header_label,
                        next_col,
                        exc,
                    )
        return col_map

    def _find_order_id_col(self, worksheet: Any) -> int | None:
        """Return 1-based column index for MaDonHang via dynamic header lookup."""
        col_map = self._resolve_order_columns(
            worksheet,
            add_missing=True,
            include_extended=False,
        )
        if col_map is not None:
            return col_map.get("order_id")

        if not hasattr(worksheet, "row_values"):
            return None
        try:
            headers = [str(h).strip() for h in worksheet.row_values(1)]
        except Exception:
            return None

        for idx, name in enumerate(headers, start=1):
            if _normalize_header(name) in _ORDER_HEADER_ALIASES["order_id"]:
                return idx

        if len(headers) <= 9 and hasattr(worksheet, "update_cell"):
            try:
                worksheet.update_cell(1, 10, self.ORDER_ID_HEADER)
                return 10
            except Exception as exc:
                logger.warning("Could not add MaDonHang header at column 10: %s", exc)
        return None

    def check_order_exists(self, order_id: str) -> bool | None:
        if not order_id:
            return False
        try:
            ws, err = self._open_worksheet()
            if ws is None:
                return None
            col_idx = self._find_order_id_col(ws)
            if col_idx is None or not hasattr(ws, "col_values"):
                return None
            values = [str(v).strip() for v in ws.col_values(col_idx)]
            return order_id in values[1:]
        except Exception:
            return None

    def send_order(
        self,
        order_payload: dict[str, Any],
        *,
        idempotency_key: str,
    ) -> OrderDeliveryResult:
        order_id = str(order_payload.get("order_id", "")).strip()
        try:
            ws, err = self._open_worksheet()
            if ws is None:
                return OrderDeliveryResult(success=False, retryable=False, error=err)

            col_map = self._resolve_order_columns(
                ws,
                add_missing=bool(order_id),
                include_extended=bool(order_id),
            )
            col_idx = col_map.get("order_id") if col_map else self._find_order_id_col(ws)
            if col_idx is not None and order_id and hasattr(ws, "col_values"):
                existing_ids = {str(v).strip() for v in ws.col_values(col_idx)[1:]}
                if order_id in existing_ids:
                    return OrderDeliveryResult(
                        success=True,
                        already_delivered=True,
                        external_ref=order_id,
                    )
            elif col_idx is None:
                logger.warning(
                    "Google Sheet DonHang lacks MaDonHang column lookup; delivery is at-least-once only for order=%s",
                    order_id,
                )

            now_str = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
            phone = str(order_payload.get("phone_number", "")).strip()
            initial_status = _sanitize_sheet_cell(order_payload.get("status", "")) or "Mới"
            field_values: dict[str, Any] = {
                "timestamp": now_str,
                "customer_name": _sanitize_sheet_cell(order_payload.get("customer_name", "")),
                "phone_number": _sanitize_sheet_cell(phone),
                "address": _sanitize_sheet_cell(order_payload.get("address", "")),
                "product_name": _sanitize_sheet_cell(order_payload.get("product_name", "")),
                "quantity": int(order_payload.get("quantity", 1)),
                "total_amount": _sanitize_sheet_cell(order_payload.get("total_amount", "")),
                "payment_method": _sanitize_sheet_cell(order_payload.get("payment_method", "")) or "Chưa xác định",
                "status": initial_status,
            }
            if order_id:
                channel_label = _infer_channel_label(
                    str(order_payload.get("conversation_id", "")),
                    str(order_payload.get("channel", "")),
                )
                field_values.update(
                    {
                        "order_id": order_id,
                        "channel": _sanitize_sheet_cell(channel_label),
                        "staff_name": _sanitize_sheet_cell(order_payload.get("staff_name", "")),
                        "updated_at": now_str,
                        "note": _sanitize_sheet_cell(order_payload.get("note", "")),
                    }
                )

            base_fields = {
                "timestamp",
                "customer_name",
                "phone_number",
                "address",
                "product_name",
                "quantity",
                "total_amount",
                "payment_method",
                "status",
            }
            use_col_map = bool(col_map and len(base_fields & set(col_map.keys())) >= 6)
            if use_col_map and col_map is not None:
                is_canonical_10 = (
                    order_id
                    and col_map.get("status") == 9
                    and col_map.get("order_id") == 10
                    and all(
                        field not in col_map
                        for field in ("channel", "staff_name", "updated_at", "note")
                    )
                )
                effective_map = dict(col_map)
                if is_canonical_10:
                    effective_map["channel"] = 11
                    effective_map["staff_name"] = 12
                    effective_map["updated_at"] = 13
                    effective_map["note"] = 14
                active_cols = {f: c for f, c in effective_map.items() if f in field_values}
                max_col = max(active_cols.values()) if active_cols else 0
                row_data: list[Any] = [""] * max_col
                for field, target_col in active_cols.items():
                    if 1 <= target_col <= max_col:
                        row_data[target_col - 1] = field_values[field]
            else:
                row_data = [
                    field_values["timestamp"],
                    field_values["customer_name"],
                    field_values["phone_number"],
                    field_values["address"],
                    field_values["product_name"],
                    field_values["quantity"],
                    field_values["total_amount"],
                    field_values["payment_method"],
                    field_values["status"],
                ]
                if order_id:
                    row_data.extend(
                        [
                            field_values["order_id"],
                            field_values["channel"],
                            field_values["staff_name"],
                            field_values["updated_at"],
                            field_values["note"],
                        ]
                    )
            ws.append_row(row_data, value_input_option="RAW")
            return OrderDeliveryResult(success=True, external_ref=order_id or idempotency_key)
        except Exception as exc:
            logger.exception("GoogleSheetOrderSink failed for order=%s", order_id)
            return OrderDeliveryResult(
                success=False,
                retryable=_is_retryable_sink_error(exc),
                error=str(exc),
            )


class WebhookOrderSink(OrderSink):
    """HTTP Webhook order sink using per-thread requests.Session and Idempotency-Key."""

    def __init__(
        self,
        *,
        webhook_url: str,
        webhook_secret: str = "",
        timeout_seconds: float = 10.0,
    ) -> None:
        self._webhook_url = webhook_url.strip()
        self._webhook_secret = webhook_secret.strip()
        self._timeout_seconds = max(1.0, float(timeout_seconds))
        self._thread_local = threading.local()
        self._caps = OrderSinkCapabilities(
            provider_name="webhook",
            destination_name="webhook",
            is_paid=False,
            requires_network=True,
            supports_idempotency=True,
            supports_lookup=False,
            notes="Sends Idempotency-Key header and optional HMAC-SHA256 signature; receiver must deduplicate.",
        )

    @property
    def capabilities(self) -> OrderSinkCapabilities:
        return self._caps

    def _get_session(self) -> requests.Session:
        session = getattr(self._thread_local, "session", None)
        if session is None:
            session = requests.Session()
            self._thread_local.session = session
        return session

    def send_order(
        self,
        order_payload: dict[str, Any],
        *,
        idempotency_key: str,
    ) -> OrderDeliveryResult:
        if not self._webhook_url:
            return OrderDeliveryResult(
                success=False,
                retryable=False,
                error="Missing ORDER_WEBHOOK_URL.",
            )

        body_bytes = json.dumps(order_payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Idempotency-Key": idempotency_key,
        }
        if self._webhook_secret:
            sig = hmac.new(
                self._webhook_secret.encode("utf-8"),
                body_bytes,
                hashlib.sha256,
            ).hexdigest()
            headers["X-Webhook-Signature"] = f"sha256={sig}"

        try:
            resp = self._get_session().post(
                self._webhook_url,
                data=body_bytes,
                headers=headers,
                timeout=self._timeout_seconds,
            )
            if 200 <= resp.status_code < 300:
                return OrderDeliveryResult(success=True, external_ref=idempotency_key)
            if resp.status_code == 409:
                return OrderDeliveryResult(
                    success=True,
                    already_delivered=True,
                    external_ref=idempotency_key,
                )
            retryable = resp.status_code == 429 or resp.status_code >= 500
            return OrderDeliveryResult(
                success=False,
                retryable=retryable,
                error=f"HTTP {resp.status_code}",
            )
        except Exception as exc:
            return OrderDeliveryResult(
                success=False,
                retryable=True,
                error=str(exc),
            )


def parse_google_credentials_json(raw: str) -> dict[str, Any]:
    """Parse Google service-account credentials from a raw JSON or base64-encoded JSON string."""
    cleaned = (raw or "").strip()
    if not cleaned:
        raise ValueError("Empty credentials JSON string")

    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    if cleaned.startswith("{"):
        try:
            parsed = json.loads(cleaned, strict=False)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass

    try:
        b64_compact = "".join(cleaned.split())
        decoded = base64.b64decode(b64_compact, validate=True).decode("utf-8")
        parsed = json.loads(decoded)
        if isinstance(parsed, dict):
            return parsed
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("GOOGLE_CREDENTIALS_JSON is neither valid JSON nor base64-encoded JSON") from exc

    raise ValueError("GOOGLE_CREDENTIALS_JSON must decode to a JSON object")


def _resolve_gspread_credentials(
    settings: Settings,
) -> tuple[dict[str, Any] | None, Path | None, str | None]:
    """Resolve Google Sheet credentials as ``(cred_dict, cred_path, error_code)``."""
    raw_json = (settings.google_credentials_json or "").strip()
    if raw_json:
        try:
            cred_dict = parse_google_credentials_json(raw_json)
            return (cred_dict, None, None)
        except ValueError as exc:
            logger.warning("Invalid GOOGLE_CREDENTIALS_JSON: %s", exc)
            return (None, None, "invalid_credentials_json")

    cred_path_str = (settings.google_credentials_path or "").strip()
    if not cred_path_str:
        return (None, None, "not_configured")

    credentials_path = Path(cred_path_str)
    if not credentials_path.exists():
        return (None, None, "credentials_not_found")

    return (None, credentials_path, None)


def get_google_sheet_credentials_status(settings: Settings) -> dict[str, Any]:
    """Return non-sensitive Google Sheet configuration and credentials status."""
    cred_dict, credentials_path, err = _resolve_gspread_credentials(settings)
    if cred_dict is not None:
        source = "env_json"
    elif credentials_path is not None:
        source = "file"
    else:
        source = "none"
    return {
        "sheet_id_configured": bool((settings.google_sheet_id or "").strip()),
        "configured": bool(err is None),
        "source": source,
        "error": err,
    }


def _open_gspread_client(
    gspread_module: Any,
    cred_dict: dict[str, Any] | None,
    cred_path: Path | None,
) -> Any:
    """Create an authenticated gspread client from an in-memory dict or credentials file."""
    if cred_dict is not None:
        return gspread_module.service_account_from_dict(cred_dict)
    return gspread_module.service_account(filename=str(cred_path))


def build_order_tool(settings: Settings) -> BaseTool | None:
    """Build the Google Sheet order creation tool when enabled and configured."""
    if not settings.enable_google_sheet:
        return None
    if not settings.google_sheet_id:
        return None

    cred_dict, credentials_path, err = _resolve_gspread_credentials(settings)
    if err is not None:
        if err == "credentials_not_found":
            logger.warning(
                "Google Sheet integration enabled, but credentials file was not found at %s",
                settings.google_credentials_path,
            )
        return None

    sink = GoogleSheetOrderSink(
        sheet_id=settings.google_sheet_id,
        credentials_path=str(credentials_path) if credentials_path else "",
        credentials_json=settings.google_credentials_json,
    )

    @tool
    def create_order_in_sheet(
        customer_name: str,
        phone_number: str,
        address: str,
        product_name: str,
        quantity: int,
        total_amount: str,
        payment_method: str = "",
    ) -> str:
        """
        Ghi đơn hàng mới vào Google Sheet sau khi khách hàng đã xem tóm tắt và xác nhận đồng ý đặt đơn.
        Chỉ gọi hàm này khi khách đã xác nhận đồng ý.
        """
        phone_res = validate_phone_number(phone_number)
        if not phone_res.is_valid:
            return f"LỖI: {phone_res.error}"

        addr_res = validate_address(address)
        if not addr_res.is_valid:
            return f"LỖI: {addr_res.error}"

        result = sink.send_order(
            {
                "order_id": "",
                "customer_name": customer_name.strip(),
                "phone_number": phone_res.normalized,
                "address": address.strip(),
                "product_name": product_name.strip(),
                "quantity": int(quantity),
                "total_amount": str(total_amount).strip(),
                "payment_method": payment_method.strip() or "Chưa xác định",
            },
            idempotency_key="",
        )
        if result.success:
            return "THÀNH CÔNG: Đã ghi đơn hàng vào hệ thống với trạng thái Mới."
        return f"LỖI HỆ THỐNG: Không thể ghi vào Sheet ({result.error})."

    return create_order_in_sheet


SUPPORT_SHEET_HEADERS = [
    "Thời gian",
    "Mã khách",
    "Mã hội thoại",
    "Kênh",
    "Lý do",
    "Nội dung & tóm tắt",
    "Trạng thái",
    "Mã phiếu",
    "Nhân viên phụ trách",
    "Thời gian cập nhật",
    "Ghi chú xử lý",
]


def _safe_update_cell(worksheet: Any, row_idx: int, col_idx: int, value: str) -> None:
    """Best-effort cell update that never fails callers on narrow/mock worksheets."""
    try:
        worksheet.update_cell(row_idx, col_idx, value)
    except Exception as exc:
        logger.debug("Optional sheet cell update skipped at r=%s c=%s: %s", row_idx, col_idx, exc)


def update_order_status_in_sheet(
    settings: Settings,
    *,
    order_id: str,
    new_status: str,
    staff_name: str = "",
    note: str = "",
) -> tuple[bool, str | None]:
    """Best-effort update of status and staff metadata on DonHang using dynamic Row 1 headers."""
    clean_id = (order_id or "").strip()
    if not settings.enable_google_sheet or not settings.google_sheet_id or not clean_id:
        return False, None
    _, credentials_path, err = _resolve_gspread_credentials(settings)
    if err is not None:
        return False, err
    try:
        sink = GoogleSheetOrderSink(
            sheet_id=settings.google_sheet_id,
            credentials_path=str(credentials_path) if credentials_path else "",
            credentials_json=settings.google_credentials_json,
        )
        ws, open_err = sink._open_worksheet()
        if ws is None:
            return False, open_err
        col_map = sink._resolve_order_columns(ws, add_missing=False, include_extended=False)
        col_idx = col_map.get("order_id") if col_map else sink._find_order_id_col(ws)
        if col_idx is None or not hasattr(ws, "col_values") or not hasattr(ws, "update_cell"):
            return False, "MaDonHang column unavailable"

        status_col = col_map.get("status", 9) if col_map else 9
        is_standard_layout = col_map is None or col_map.get("status") in (None, 9)
        staff_col = (
            col_map["staff_name"]
            if col_map and "staff_name" in col_map
            else (12 if is_standard_layout else None)
        )
        updated_col = (
            col_map["updated_at"]
            if col_map and "updated_at" in col_map
            else (13 if is_standard_layout else None)
        )
        note_col = (
            col_map["note"]
            if col_map and "note" in col_map
            else (14 if is_standard_layout else None)
        )

        now_str = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
        clean_status = _sanitize_sheet_cell(new_status)
        clean_staff = _sanitize_sheet_cell(staff_name)
        clean_note = _sanitize_sheet_cell(note)
        values = [str(v).strip() for v in ws.col_values(col_idx)]
        for row_idx, val in enumerate(values[1:], start=2):
            if val == clean_id:
                cell_updates = [
                    {"range": f"{_col_letter(status_col)}{row_idx}", "values": [[clean_status]]},
                ]
                if updated_col is not None:
                    cell_updates.append(
                        {"range": f"{_col_letter(updated_col)}{row_idx}", "values": [[now_str]]}
                    )
                if clean_staff and staff_col is not None:
                    cell_updates.append(
                        {"range": f"{_col_letter(staff_col)}{row_idx}", "values": [[clean_staff]]}
                    )
                if clean_note and note_col is not None:
                    cell_updates.append(
                        {"range": f"{_col_letter(note_col)}{row_idx}", "values": [[clean_note]]}
                    )
                if hasattr(ws, "batch_update"):
                    ws.batch_update(cell_updates, value_input_option="RAW")
                else:
                    ws.update_cell(row_idx, status_col, clean_status)
                    if clean_staff and staff_col is not None:
                        _safe_update_cell(ws, row_idx, staff_col, clean_staff)
                    if updated_col is not None:
                        _safe_update_cell(ws, row_idx, updated_col, now_str)
                    if clean_note and note_col is not None:
                        _safe_update_cell(ws, row_idx, note_col, clean_note)
                return True, None
        return False, "order_id not found in sheet"
    except Exception as exc:
        logger.warning("Failed updating Google Sheet status for order=%s: %s", clean_id, exc)
        return False, str(exc)


def append_support_request_to_sheet(
    settings: Settings,
    *,
    user_id: str,
    conversation_id: str,
    channel: str,
    reason_label: str,
    content_and_summary: str,
    status: str = "Chờ xử lý",
    handoff_id: str = "",
    staff_name: str = "",
    note: str = "",
) -> tuple[bool, str]:
    """Append a customer support escalation row to the configured Google Sheet tab."""
    if not settings.enable_google_sheet:
        return (False, "disabled")
    if not settings.google_sheet_id:
        return (False, "not_configured")

    cred_dict, credentials_path, err = _resolve_gspread_credentials(settings)
    if err is not None:
        if err == "credentials_not_found":
            logger.warning(
                "Google Sheet support integration enabled, but credentials file was not found at %s",
                settings.google_credentials_path,
            )
        return (False, err)

    try:
        import gspread

        gc = _open_gspread_client(gspread, cred_dict, credentials_path)
        sh = gc.open_by_key(settings.google_sheet_id)
        sheet_name = (settings.google_support_sheet_name or "Cần hỗ trợ").strip() or "Cần hỗ trợ"

        try:
            worksheet = sh.worksheet(sheet_name)
        except gspread.exceptions.WorksheetNotFound:
            worksheet = sh.add_worksheet(
                title=sheet_name,
                rows=1000,
                cols=len(SUPPORT_SHEET_HEADERS),
            )
            worksheet.append_row(SUPPORT_SHEET_HEADERS, value_input_option="RAW")
        else:
            if not worksheet.row_values(1):
                worksheet.append_row(SUPPORT_SHEET_HEADERS, value_input_option="RAW")

        now_str = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
        resolved_ho_id = (handoff_id or "").strip().upper() or _extract_handoff_id(content_and_summary)
        row_data = [
            now_str,
            _sanitize_sheet_cell(user_id),
            _sanitize_sheet_cell(conversation_id),
            _sanitize_sheet_cell(_infer_channel_label(conversation_id, channel)),
            _sanitize_sheet_cell(reason_label),
            _sanitize_sheet_cell(content_and_summary),
            _sanitize_sheet_cell(status),
            _sanitize_sheet_cell(resolved_ho_id),
            _sanitize_sheet_cell(staff_name),
            now_str,
            _sanitize_sheet_cell(note),
        ]
        worksheet.append_row(row_data, value_input_option="RAW")
        return (True, "")
    except Exception as exc:
        logger.exception("Failed to append support request to Google Sheet")
        return (False, str(exc))


def update_support_request_in_sheet(
    settings: Settings,
    *,
    handoff_id: str,
    content_and_summary: str,
    status: str | None = None,
) -> tuple[bool, str | None]:
    """Update column 6 (Nội dung & tóm tắt), optional column 7 (Trạng thái), and column 10 (Thời gian cập nhật).

    Matches column 8 (Mã phiếu) first, falling back to bottom-up "[HO-...]" marker lookup in column 6.
    """
    clean_id = (handoff_id or "").strip().upper()
    if not settings.enable_google_sheet:
        return False, "disabled"
    if not settings.google_sheet_id:
        return False, "not_configured"
    if not clean_id:
        return False, "missing_handoff_id"
    cred_dict, credentials_path, err = _resolve_gspread_credentials(settings)
    if err is not None:
        return False, err
    try:
        import gspread

        gc = _open_gspread_client(gspread, cred_dict, credentials_path)
        sh = gc.open_by_key(settings.google_sheet_id)
        sheet_name = (settings.google_support_sheet_name or "Cần hỗ trợ").strip() or "Cần hỗ trợ"
        ws = sh.worksheet(sheet_name)
        if not hasattr(ws, "col_values") or not hasattr(ws, "update_cell"):
            return False, "worksheet does not support row update"

        matched_row: int | None = None
        try:
            id_values = [str(v or "").strip().upper() for v in ws.col_values(8)]
            for row_idx in range(len(id_values), 1, -1):
                if id_values[row_idx - 1] == clean_id:
                    matched_row = row_idx
                    break
        except Exception:
            matched_row = None

        if matched_row is None:
            marker = f"[{clean_id}]"
            values = [str(v or "") for v in ws.col_values(6)]
            for row_idx in range(len(values), 1, -1):
                if marker in values[row_idx - 1].upper():
                    matched_row = row_idx
                    break

        if matched_row is None:
            return False, "handoff_id not found in support sheet"

        now_str = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
        clean_summary = _sanitize_sheet_cell(content_and_summary)
        clean_status = _sanitize_sheet_cell(status) if status is not None and str(status).strip() else ""
        if hasattr(ws, "batch_update"):
            cell_updates = [
                {"range": f"F{matched_row}", "values": [[clean_summary]]},
                {"range": f"J{matched_row}", "values": [[now_str]]},
            ]
            if clean_status:
                cell_updates.append({"range": f"G{matched_row}", "values": [[clean_status]]})
            ws.batch_update(cell_updates, value_input_option="RAW")
        else:
            ws.update_cell(matched_row, 6, clean_summary)
            if clean_status:
                ws.update_cell(matched_row, 7, clean_status)
            _safe_update_cell(ws, matched_row, 10, now_str)
        return True, None
    except Exception as exc:
        logger.warning("Failed updating support sheet request for handoff=%s: %s", clean_id, exc)
        return False, str(exc)


def update_support_status_in_sheet(
    settings: Settings,
    *,
    handoff_id: str,
    new_status: str,
    staff_name: str = "",
    note: str = "",
) -> tuple[bool, str | None]:
    """Best-effort update of status (col 7) and staff metadata (cols 9-11) on the support sheet."""
    clean_id = (handoff_id or "").strip().upper()
    if not settings.enable_google_sheet or not settings.google_sheet_id or not clean_id:
        return False, None
    cred_dict, credentials_path, err = _resolve_gspread_credentials(settings)
    if err is not None:
        return False, err
    try:
        import gspread

        gc = _open_gspread_client(gspread, cred_dict, credentials_path)
        sh = gc.open_by_key(settings.google_sheet_id)
        sheet_name = (settings.google_support_sheet_name or "Cần hỗ trợ").strip() or "Cần hỗ trợ"
        ws = sh.worksheet(sheet_name)
        if not hasattr(ws, "col_values") or not hasattr(ws, "update_cell"):
            return False, "worksheet does not support status update"

        matched_row: int | None = None
        # Prefer exact match on column 8 (Mã phiếu) when populated.
        try:
            id_values = [str(v or "").strip().upper() for v in ws.col_values(8)]
            for row_idx in range(len(id_values), 1, -1):
                if id_values[row_idx - 1] == clean_id:
                    matched_row = row_idx
                    break
        except Exception:
            matched_row = None

        # Fallback to legacy marker "[HO-...]" in column 6 (Nội dung & tóm tắt).
        if matched_row is None:
            marker = f"[{clean_id}]"
            values = [str(v or "") for v in ws.col_values(6)]
            for row_idx in range(len(values), 1, -1):
                if marker in values[row_idx - 1].upper():
                    matched_row = row_idx
                    break

        if matched_row is None:
            return False, "handoff_id not found in support sheet"

        now_str = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
        clean_status = _sanitize_sheet_cell(new_status)
        clean_staff = _sanitize_sheet_cell(staff_name)
        clean_note = _sanitize_sheet_cell(note)
        if hasattr(ws, "batch_update"):
            cell_updates = [
                {"range": f"G{matched_row}", "values": [[clean_status]]},
                {"range": f"J{matched_row}", "values": [[now_str]]},
            ]
            if clean_staff:
                cell_updates.append({"range": f"I{matched_row}", "values": [[clean_staff]]})
            if clean_note:
                cell_updates.append({"range": f"K{matched_row}", "values": [[clean_note]]})
            ws.batch_update(cell_updates, value_input_option="RAW")
        else:
            ws.update_cell(matched_row, 7, clean_status)
            if clean_staff:
                _safe_update_cell(ws, matched_row, 9, clean_staff)
            _safe_update_cell(ws, matched_row, 10, now_str)
            if clean_note:
                _safe_update_cell(ws, matched_row, 11, clean_note)
        return True, None
    except Exception as exc:
        logger.warning("Failed updating support sheet status for handoff=%s: %s", clean_id, exc)
        return False, str(exc)


def _rgb(hex_color: str) -> dict[str, float]:
    h = hex_color.lstrip("#")
    return {
        "red": int(h[0:2], 16) / 255.0,
        "green": int(h[2:4], 16) / 255.0,
        "blue": int(h[4:6], 16) / 255.0,
    }


def _col_letter(n: int) -> str:
    """Convert 1-based column index to Excel/Sheets A1 column letter."""
    res = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        res = chr(65 + rem) + res
    return res


def _get_or_create_worksheet(
    sh: Any,
    gspread_module: Any,
    *,
    title: str,
    rows: int,
    cols: int,
) -> tuple[Any, bool]:
    try:
        ws = sh.worksheet(title)
        if ws.col_count < cols or ws.row_count < rows:
            ws.resize(rows=max(ws.row_count, rows), cols=max(ws.col_count, cols))
        return ws, False
    except gspread_module.exceptions.WorksheetNotFound:
        ws = sh.add_worksheet(title=title, rows=rows, cols=cols)
        return ws, True


def _quote_sheet_title(title: str) -> str:
    if any(ch in title for ch in (" ", "-", "&", "'")):
        escaped = title.replace("'", "''")
        return f"'{escaped}'"
    return title


def _cond_format_rule(
    sheet_id: int,
    start_row: int,
    end_row: int,
    start_col: int,
    end_col: int,
    text_eq: str,
    bg_hex: str,
    fg_hex: str = "#111827",
) -> dict[str, Any]:
    return {
        "addConditionalFormatRule": {
            "rule": {
                "ranges": [
                    {
                        "sheetId": sheet_id,
                        "startRowIndex": start_row,
                        "endRowIndex": end_row,
                        "startColumnIndex": start_col,
                        "endColumnIndex": end_col,
                    }
                ],
                "booleanRule": {
                    "condition": {
                        "type": "TEXT_EQ",
                        "values": [{"userEnteredValue": text_eq}],
                    },
                    "format": {
                        "backgroundColor": _rgb(bg_hex),
                        "textFormat": {
                            "foregroundColor": _rgb(fg_hex),
                            "bold": True,
                        },
                    },
                },
            },
            "index": 0,
        }
    }


def _header_style_request(sheet_id: int, num_cols: int, row_index: int = 0) -> dict[str, Any]:
    return {
        "repeatCell": {
            "range": {
                "sheetId": sheet_id,
                "startRowIndex": row_index,
                "endRowIndex": row_index + 1,
                "startColumnIndex": 0,
                "endColumnIndex": num_cols,
            },
            "cell": {
                "userEnteredFormat": {
                    "backgroundColor": _rgb("#0F766E"),
                    "textFormat": {
                        "foregroundColor": _rgb("#FFFFFF"),
                        "bold": True,
                        "fontSize": 10,
                    },
                    "horizontalAlignment": "CENTER",
                    "verticalAlignment": "MIDDLE",
                    "wrapStrategy": "WRAP",
                }
            },
            "fields": "userEnteredFormat(backgroundColor,textFormat,horizontalAlignment,verticalAlignment,wrapStrategy)",
        }
    }


def _column_widths_requests(sheet_id: int, widths: list[int]) -> list[dict[str, Any]]:
    reqs: list[dict[str, Any]] = []
    for idx, px in enumerate(widths):
        reqs.append(
            {
                "updateDimensionProperties": {
                    "range": {
                        "sheetId": sheet_id,
                        "dimension": "COLUMNS",
                        "startIndex": idx,
                        "endIndex": idx + 1,
                    },
                    "properties": {"pixelSize": px},
                    "fields": "pixelSize",
                }
            }
        )
    return reqs


def _wrap_data_columns_request(sheet_id: int, start_col: int, end_col: int, max_rows: int = 1000) -> dict[str, Any]:
    return {
        "repeatCell": {
            "range": {
                "sheetId": sheet_id,
                "startRowIndex": 1,
                "endRowIndex": max_rows,
                "startColumnIndex": start_col,
                "endColumnIndex": end_col,
            },
            "cell": {
                "userEnteredFormat": {
                    "wrapStrategy": "WRAP",
                    "verticalAlignment": "TOP",
                }
            },
            "fields": "userEnteredFormat(wrapStrategy,verticalAlignment)",
        }
    }


def _status_dropdown_request(
    sheet_id: int,
    col_index: int,
    options: list[str],
    max_rows: int = 1000,
) -> dict[str, Any]:
    return {
        "setDataValidation": {
            "range": {
                "sheetId": sheet_id,
                "startRowIndex": 1,
                "endRowIndex": max_rows,
                "startColumnIndex": col_index,
                "endColumnIndex": col_index + 1,
            },
            "rule": {
                "condition": {
                    "type": "ONE_OF_LIST",
                    "values": [{"userEnteredValue": opt} for opt in options],
                },
                "showCustomUi": True,
                "strict": False,
            },
        }
    }


def setup_staff_google_sheet_workspace(settings: Settings) -> dict[str, Any]:
    """Idempotently configure staff-friendly tabs, columns, formulas, dropdowns, and colors.

    Preserves all existing rows in ``DonHang`` and ``Cần hỗ trợ``.
    """
    if not settings.google_sheet_id:
        raise ValueError("Missing GOOGLE_SHEET_ID")
    cred_dict, credentials_path, err = _resolve_gspread_credentials(settings)
    if err is not None:
        raise RuntimeError(f"Google Sheet credentials unavailable: {err}")

    import gspread

    gc = _open_gspread_client(gspread, cred_dict, credentials_path)
    sh = gc.open_by_key(settings.google_sheet_id)
    support_tab_name = (settings.google_support_sheet_name or "Cần hỗ trợ").strip() or "Cần hỗ trợ"
    support_ref = _quote_sheet_title(support_tab_name)

    order_ws, _ = _get_or_create_worksheet(sh, gspread, title="DonHang", rows=1000, cols=len(ORDER_SHEET_HEADERS))
    support_ws, _ = _get_or_create_worksheet(
        sh, gspread, title=support_tab_name, rows=1000, cols=len(SUPPORT_SHEET_HEADERS)
    )
    overview_ws, _ = _get_or_create_worksheet(sh, gspread, title="Tổng quan", rows=50, cols=10)
    pending_order_ws, _ = _get_or_create_worksheet(
        sh, gspread, title="Đơn đang chờ duyệt", rows=1000, cols=len(ORDER_SHEET_HEADERS)
    )
    processing_order_ws, _ = _get_or_create_worksheet(
        sh, gspread, title="Đơn đang xử lý", rows=1000, cols=len(ORDER_SHEET_HEADERS)
    )
    done_order_ws, _ = _get_or_create_worksheet(
        sh, gspread, title="Đơn hoàn thành & Hủy", rows=1000, cols=len(ORDER_SHEET_HEADERS)
    )
    open_support_ws, _ = _get_or_create_worksheet(
        sh, gspread, title="Hỗ trợ cần xử lý", rows=1000, cols=len(SUPPORT_SHEET_HEADERS)
    )

    # 1. Update headers on source tabs WITHOUT touching any existing data rows or relabeling custom layouts
    order_last_col = _col_letter(len(ORDER_SHEET_HEADERS))
    support_last_col = _col_letter(len(SUPPORT_SHEET_HEADERS))
    existing_order_headers: list[str] = []
    has_existing_order_rows = False
    if hasattr(order_ws, "row_values"):
        try:
            existing_order_headers = [str(h).strip() for h in order_ws.row_values(1)]
            while existing_order_headers and not existing_order_headers[-1]:
                existing_order_headers.pop()
        except Exception:
            existing_order_headers = []
    if hasattr(order_ws, "col_values"):
        try:
            has_existing_order_rows = len(order_ws.col_values(1)) > 1
        except Exception:
            has_existing_order_rows = False

    def _is_prefix_compatible_order_headers(curr: list[str]) -> bool:
        if not curr:
            return True
        for idx, curr_name in enumerate(curr):
            if idx >= len(ORDER_SHEET_HEADERS):
                return False
            expected_norm = _normalize_header(ORDER_SHEET_HEADERS[idx])
            curr_norm = _normalize_header(curr_name)
            matched_expected = any(
                curr_norm in aliases and expected_norm in aliases
                for aliases in _ORDER_HEADER_ALIASES.values()
            )
            if curr_norm != expected_norm and not matched_expected:
                return False
        return True

    if has_existing_order_rows and not _is_prefix_compatible_order_headers(existing_order_headers):
        logger.warning(
            "DonHang already has custom header layout with data rows; appending missing headers safely without overwriting existing labels."
        )
        sink_helper = GoogleSheetOrderSink(sheet_id=settings.google_sheet_id)
        sink_helper._resolve_order_columns(order_ws, add_missing=True, include_extended=True)
    else:
        order_ws.update(values=[ORDER_SHEET_HEADERS], range_name=f"A1:{order_last_col}1", value_input_option="RAW")
    support_ws.update(values=[SUPPORT_SHEET_HEADERS], range_name=f"A1:{support_last_col}1", value_input_option="RAW")

    # 2. Safely backfill column H (Mã phiếu) on existing support rows that already have [HO-...] in col F
    backfilled_support_ids = 0
    if hasattr(support_ws, "col_values") and hasattr(support_ws, "batch_update"):
        col_f = support_ws.col_values(6)
        col_h = support_ws.col_values(8)
        updates: list[dict[str, Any]] = []
        for idx in range(1, len(col_f)):
            existing_h = str(col_h[idx]).strip() if idx < len(col_h) else ""
            if existing_h:
                continue
            extracted = _extract_handoff_id(str(col_f[idx]))
            if extracted:
                updates.append({"range": f"H{idx + 1}", "values": [[extracted]]})
        if updates:
            support_ws.batch_update(updates, value_input_option="RAW")
            backfilled_support_ids = len(updates)

    # Detect spreadsheet locale so formula argument separator works in both vi_VN (';') and en_US (',')
    arg_sep = ","
    if hasattr(sh, "fetch_sheet_metadata"):
        try:
            prop_meta = sh.fetch_sheet_metadata(params={"fields": "properties.locale"})
            locale_str = str((prop_meta or {}).get("properties", {}).get("locale") or "").strip().lower()
            if locale_str.startswith(("vi", "fr", "de", "es", "it", "pt", "ru", "pl", "nl", "tr", "sv", "no", "da", "fi")):
                arg_sep = ";"
        except Exception:
            arg_sep = ","

    # 3. Configure filtered view tabs using dynamic Google Sheets formulas
    pending_order_ws.update(
        values=[ORDER_SHEET_HEADERS], range_name=f"A1:{order_last_col}1", value_input_option="RAW"
    )
    pending_order_ws.update(
        values=[
            [
                f'=IFERROR(FILTER(DonHang!A2:N{arg_sep} (DonHang!I2:I="Chờ duyệt")+(DonHang!I2:I="Mới")){arg_sep} "Hiện không có đơn đang chờ duyệt")'
            ]
        ],
        range_name="A2",
        value_input_option="USER_ENTERED",
    )

    processing_order_ws.update(
        values=[ORDER_SHEET_HEADERS], range_name=f"A1:{order_last_col}1", value_input_option="RAW"
    )
    processing_order_ws.update(
        values=[
            [
                f'=IFERROR(FILTER(DonHang!A2:N{arg_sep} (DonHang!I2:I="Đang xử lý")+(DonHang!I2:I="Đã duyệt")+(DonHang!I2:I="Đang giao")){arg_sep} "Hiện không có đơn đang xử lý")'
            ]
        ],
        range_name="A2",
        value_input_option="USER_ENTERED",
    )

    done_order_ws.update(
        values=[ORDER_SHEET_HEADERS], range_name=f"A1:{order_last_col}1", value_input_option="RAW"
    )
    done_order_ws.update(
        values=[
            [
                f'=IFERROR(FILTER(DonHang!A2:N{arg_sep} (DonHang!I2:I="Hoàn thành")+(DonHang!I2:I="Đã hủy")){arg_sep} "Hiện chưa có đơn hoàn thành hoặc đã hủy")'
            ]
        ],
        range_name="A2",
        value_input_option="USER_ENTERED",
    )

    open_support_ws.update(
        values=[SUPPORT_SHEET_HEADERS], range_name=f"A1:{support_last_col}1", value_input_option="RAW"
    )
    open_support_ws.update(
        values=[
            [
                f'=IFERROR(FILTER({support_ref}!A2:K{arg_sep} ({support_ref}!G2:G="Chờ xử lý")+({support_ref}!G2:G="Đang xử lý")){arg_sep} "Hiện không có phiếu hỗ trợ đang mở")'
            ]
        ],
        range_name="A2",
        value_input_option="USER_ENTERED",
    )

    # 4. Configure Overview Dashboard tab ('Tổng quan')
    overview_rows = [
        ["BẢNG ĐIỀU KHIỂN VẬN HÀNH — DT FOOD"],
        ["Tự động cập nhật từ tab DonHang và Cần hỗ trợ. Nhân viên chỉ sửa trạng thái ở tab gốc DonHang / Cần hỗ trợ."],
        [],
        ["1. TỔNG HỢP ĐƠN HÀNG (tab DonHang)"],
        [
            "Đơn đang chờ duyệt",
            "Đơn đang xử lý",
            "Đơn đã duyệt",
            "Đơn đang giao",
            "Đơn hoàn thành",
            "Đơn đã hủy",
            "Tổng số đơn",
        ],
        [
            f'=COUNTIF(DonHang!I2:I{arg_sep}"Chờ duyệt")+COUNTIF(DonHang!I2:I{arg_sep}"Mới")',
            f'=COUNTIF(DonHang!I2:I{arg_sep}"Đang xử lý")+COUNTIF(DonHang!I2:I{arg_sep}"Đã duyệt")+COUNTIF(DonHang!I2:I{arg_sep}"Đang giao")',
            f'=COUNTIF(DonHang!I2:I{arg_sep}"Đã duyệt")',
            f'=COUNTIF(DonHang!I2:I{arg_sep}"Đang giao")',
            f'=COUNTIF(DonHang!I2:I{arg_sep}"Hoàn thành")',
            f'=COUNTIF(DonHang!I2:I{arg_sep}"Đã hủy")',
            "=COUNTA(DonHang!A2:A)",
        ],
        [],
        [f"2. TỔNG HỢP HỖ TRỢ KHÁCH HÀNG (tab {support_tab_name})"],
        ["Phiếu chờ xử lý", "Phiếu đang xử lý", "Phiếu đã xử lý", "Tổng phiếu hỗ trợ"],
        [
            f'=COUNTIF({support_ref}!G2:G{arg_sep}"Chờ xử lý")',
            f'=COUNTIF({support_ref}!G2:G{arg_sep}"Đang xử lý")',
            f'=COUNTIF({support_ref}!G2:G{arg_sep}"Đã xử lý")',
            f"=COUNTA({support_ref}!A2:A)",
        ],
        [],
        ["3. HƯỚNG DẪN NHANH CHO NHÂN VIÊN"],
        ["Thao tác / Lệnh", "Công dụng"],
        ["Dropdown cột Trạng thái (DonHang / Cần hỗ trợ)", "Chọn trạng thái trực tiếp; các tab lọc & Tổng quan tự cập nhật ngay."],
        ["KHÔNG sửa trực tiếp tab lọc", "Các tab 'Đơn đang chờ duyệt', 'Đơn đang xử lý', 'Đơn hoàn thành & Hủy', 'Hỗ trợ cần xử lý' chạy bằng công thức FILTER tự động."],
        ["/don", "Xem danh sách đơn hàng đang chờ duyệt trên Messenger."],
        ["/duyet <MãĐơn>", "Duyệt đơn hàng, gửi tin xác nhận cho khách & tự đổi Trạng thái = 'Đã duyệt' trên Sheet."],
        ["/huy_don <MãĐơn> [lý do]", "Hủy đơn hàng, báo khách & ghi lý do hủy vào cột Ghi chú trên Sheet."],
        ["/ds", "Xem danh sách phiếu hỗ trợ đang mở (Chờ tiếp nhận / Đang xử lý)."],
        ["/nhan <HO-...>", "Tiếp nhận phiếu hỗ trợ, tạm dừng bot AI & đổi Trạng thái = 'Đang xử lý'."],
        ["/tl <HO-...> <nội dung>", "Nhắn tin trả lời khách thông qua bot Messenger."],
        ["/dong <HO-...>", "Đóng phiếu hỗ trợ, bật lại bot AI & đổi Trạng thái = 'Đã xử lý'."],
        ["Cảnh báo khóa [DT-GUARD]", "4 tab lọc, Tổng quan và các cột gốc (tên/SĐT/địa chỉ/mã đơn/mã phiếu) có cảnh báo xác nhận trước khi sửa/xóa."],
        ["/xacnhan | /huy", "Khi bật xác nhận 2 bước (STAFF_COMMAND_REQUIRE_CONFIRMATION=true): xác nhận hoặc hủy thao tác /duyet, /huy_don, /dong."],
    ]
    overview_ws.update(values=overview_rows, range_name="A1", value_input_option="USER_ENTERED")

    # 5. Apply visual formatting, tab order, dropdowns, conditional formatting, filters & warning protections
    ordered_tabs = [
        overview_ws,
        pending_order_ws,
        processing_order_ws,
        done_order_ws,
        order_ws,
        open_support_ws,
        support_ws,
    ]
    requests_batch: list[dict[str, Any]] = []
    existing_guard_ids: list[int] = []

    # Clear existing conditional format rules & [DT-GUARD] protected ranges on managed sheets so re-runs stay idempotent
    try:
        meta = sh.fetch_sheet_metadata(
            params={
                "fields": "sheets(properties.sheetId,conditionalFormats,protectedRanges(protectedRangeId,description))"
            }
        )
        managed_ids = {ws.id for ws in ordered_tabs}
        for s_meta in meta.get("sheets", []):
            sid = s_meta.get("properties", {}).get("sheetId")
            if sid not in managed_ids:
                continue
            cf_count = len(s_meta.get("conditionalFormats", []))
            for idx in range(cf_count - 1, -1, -1):
                requests_batch.append(
                    {"deleteConditionalFormatRule": {"sheetId": sid, "index": idx}}
                )
            for pr in s_meta.get("protectedRanges", []):
                pr_id = pr.get("protectedRangeId")
                desc = str(pr.get("description") or "")
                if pr_id is not None and _PROTECTED_RANGE_MARKER in desc:
                    existing_guard_ids.append(int(pr_id))
    except Exception as exc:
        logger.debug("Skipping conditional format / protected range cleanup: %s", exc)

    # Tab ordering
    for pos, ws in enumerate(ordered_tabs):
        requests_batch.append(
            {
                "updateSheetProperties": {
                    "properties": {"sheetId": ws.id, "index": pos},
                    "fields": "index",
                }
            }
        )

    order_widths = [145, 160, 120, 260, 220, 80, 125, 150, 125, 175, 115, 150, 145, 220]
    support_widths = [145, 150, 175, 110, 190, 380, 120, 175, 160, 145, 220]
    order_status_colors = [
        ("Mới", "#FEF3C7", "#92400E"),
        ("Chờ duyệt", "#FEF3C7", "#92400E"),
        ("Đang xử lý", "#DBEAFE", "#1E40AF"),
        ("Đang giao", "#E0F2FE", "#075985"),
        ("Đã duyệt", "#DCFCE7", "#166534"),
        ("Hoàn thành", "#BBF7D0", "#14532D"),
        ("Đã hủy", "#FEE2E2", "#991B1B"),
    ]
    support_status_colors = [
        ("Chờ xử lý", "#FEF3C7", "#92400E"),
        ("Đang xử lý", "#DBEAFE", "#1E40AF"),
        ("Đã xử lý", "#DCFCE7", "#166534"),
    ]

    def _datetime_format_request(sheet_id: int, col_idx: int, max_rows: int = 1000) -> dict[str, Any]:
        return {
            "repeatCell": {
                "range": {
                    "sheetId": sheet_id,
                    "startRowIndex": 1,
                    "endRowIndex": max_rows,
                    "startColumnIndex": col_idx,
                    "endColumnIndex": col_idx + 1,
                },
                "cell": {
                    "userEnteredFormat": {
                        "numberFormat": {"type": "DATE_TIME", "pattern": "dd/MM/yyyy HH:mm:ss"}
                    }
                },
                "fields": "userEnteredFormat.numberFormat",
            }
        }

    for ws in (order_ws, pending_order_ws, processing_order_ws, done_order_ws):
        requests_batch.append(
            {
                "updateSheetProperties": {
                    "properties": {"sheetId": ws.id, "gridProperties": {"frozenRowCount": 1}},
                    "fields": "gridProperties.frozenRowCount",
                }
            }
        )
        requests_batch.append(_header_style_request(ws.id, len(ORDER_SHEET_HEADERS), row_index=0))
        requests_batch.extend(_column_widths_requests(ws.id, order_widths))
        requests_batch.append(_datetime_format_request(ws.id, 0))
        requests_batch.append(_datetime_format_request(ws.id, 12))
        requests_batch.append(_wrap_data_columns_request(ws.id, 3, 5))
        requests_batch.append(_wrap_data_columns_request(ws.id, 13, 14))
        for label, bg, fg in order_status_colors:
            requests_batch.append(_cond_format_rule(ws.id, 1, 1000, 8, 9, label, bg, fg))

    for ws in (support_ws, open_support_ws):
        requests_batch.append(
            {
                "updateSheetProperties": {
                    "properties": {"sheetId": ws.id, "gridProperties": {"frozenRowCount": 1}},
                    "fields": "gridProperties.frozenRowCount",
                }
            }
        )
        requests_batch.append(_header_style_request(ws.id, len(SUPPORT_SHEET_HEADERS), row_index=0))
        requests_batch.extend(_column_widths_requests(ws.id, support_widths))
        requests_batch.append(_datetime_format_request(ws.id, 0))
        requests_batch.append(_datetime_format_request(ws.id, 9))
        requests_batch.append(_wrap_data_columns_request(ws.id, 5, 6))
        requests_batch.append(_wrap_data_columns_request(ws.id, 10, 11))
        for label, bg, fg in support_status_colors:
            requests_batch.append(_cond_format_rule(ws.id, 1, 1000, 6, 7, label, bg, fg))

    # Data validation dropdowns (status + staff directory) & basic filters ONLY on editable source tabs
    staff_options = resolve_staff_directory_options(settings)
    requests_batch.append(_status_dropdown_request(order_ws.id, 8, ORDER_STATUS_OPTIONS))
    requests_batch.append(_status_dropdown_request(order_ws.id, 11, staff_options))
    requests_batch.append(_status_dropdown_request(support_ws.id, 6, SUPPORT_STATUS_OPTIONS))
    requests_batch.append(_status_dropdown_request(support_ws.id, 8, staff_options))
    requests_batch.append(
        {
            "setBasicFilter": {
                "filter": {
                    "range": {
                        "sheetId": order_ws.id,
                        "startRowIndex": 0,
                        "endRowIndex": 1000,
                        "startColumnIndex": 0,
                        "endColumnIndex": len(ORDER_SHEET_HEADERS),
                    }
                }
            }
        }
    )
    requests_batch.append(
        {
            "setBasicFilter": {
                "filter": {
                    "range": {
                        "sheetId": support_ws.id,
                        "startRowIndex": 0,
                        "endRowIndex": 1000,
                        "startColumnIndex": 0,
                        "endColumnIndex": len(SUPPORT_SHEET_HEADERS),
                    }
                }
            }
        }
    )

    # Overview styling
    requests_batch.append(_header_style_request(overview_ws.id, 7, row_index=4))
    requests_batch.append(_header_style_request(overview_ws.id, 4, row_index=8))
    requests_batch.append(_header_style_request(overview_ws.id, 2, row_index=12))
    requests_batch.extend(_column_widths_requests(overview_ws.id, [220, 260, 150, 150, 150, 140, 140]))
    requests_batch.append(
        {
            "repeatCell": {
                "range": {
                    "sheetId": overview_ws.id,
                    "startRowIndex": 0,
                    "endRowIndex": 1,
                    "startColumnIndex": 0,
                    "endColumnIndex": 7,
                },
                "cell": {
                    "userEnteredFormat": {
                        "backgroundColor": _rgb("#115E59"),
                        "textFormat": {"foregroundColor": _rgb("#FFFFFF"), "bold": True, "fontSize": 14},
                        "verticalAlignment": "MIDDLE",
                    }
                },
                "fields": "userEnteredFormat(backgroundColor,textFormat,verticalAlignment)",
            }
        }
    )
    for kpi_row in (5, 9):
        end_col = 7 if kpi_row == 5 else 4
        requests_batch.append(
            {
                "repeatCell": {
                    "range": {
                        "sheetId": overview_ws.id,
                        "startRowIndex": kpi_row,
                        "endRowIndex": kpi_row + 1,
                        "startColumnIndex": 0,
                        "endColumnIndex": end_col,
                    },
                    "cell": {
                        "userEnteredFormat": {
                            "backgroundColor": _rgb("#F0FDFA"),
                            "textFormat": {"foregroundColor": _rgb("#0F766E"), "bold": True, "fontSize": 16},
                            "horizontalAlignment": "CENTER",
                            "verticalAlignment": "MIDDLE",
                        }
                    },
                    "fields": "userEnteredFormat(backgroundColor,textFormat,horizontalAlignment,verticalAlignment)",
                }
            }
        )
    # Highlight "Đơn đang chờ duyệt" (A6) amber and "Đơn đang xử lý" (B6) blue on overview
    requests_batch.append(
        {
            "repeatCell": {
                "range": {"sheetId": overview_ws.id, "startRowIndex": 5, "endRowIndex": 6, "startColumnIndex": 0, "endColumnIndex": 1},
                "cell": {"userEnteredFormat": {"backgroundColor": _rgb("#FEF3C7"), "textFormat": {"foregroundColor": _rgb("#92400E"), "bold": True, "fontSize": 16}}},
                "fields": "userEnteredFormat(backgroundColor,textFormat)",
            }
        }
    )
    requests_batch.append(
        {
            "repeatCell": {
                "range": {"sheetId": overview_ws.id, "startRowIndex": 5, "endRowIndex": 6, "startColumnIndex": 1, "endColumnIndex": 2},
                "cell": {"userEnteredFormat": {"backgroundColor": _rgb("#DBEAFE"), "textFormat": {"foregroundColor": _rgb("#1E40AF"), "bold": True, "fontSize": 16}}},
                "fields": "userEnteredFormat(backgroundColor,textFormat)",
            }
        }
    )

    if hasattr(sh, "batch_update") and requests_batch:
        sh.batch_update({"requests": requests_batch})

    # Apply warning-only Protected Ranges separately so lack of owner permission never breaks workspace setup
    protected_ranges_applied = 0
    if hasattr(sh, "batch_update"):
        guard_requests: list[dict[str, Any]] = [
            {"deleteProtectedRange": {"protectedRangeId": pr_id}} for pr_id in existing_guard_ids
        ]

        def _warn_protect_sheet(ws: Any, description: str) -> dict[str, Any]:
            return {
                "addProtectedRange": {
                    "protectedRange": {
                        "range": {"sheetId": ws.id},
                        "description": f"{_PROTECTED_RANGE_MARKER} {description}",
                        "warningOnly": True,
                    }
                }
            }

        def _warn_protect_range(
            ws: Any,
            *,
            start_row: int,
            end_row: int,
            start_col: int,
            end_col: int,
            description: str,
        ) -> dict[str, Any]:
            return {
                "addProtectedRange": {
                    "protectedRange": {
                        "range": {
                            "sheetId": ws.id,
                            "startRowIndex": start_row,
                            "endRowIndex": end_row,
                            "startColumnIndex": start_col,
                            "endColumnIndex": end_col,
                        },
                        "description": f"{_PROTECTED_RANGE_MARKER} {description}",
                        "warningOnly": True,
                    }
                }
            }

        auto_tab_msg = "Tab tự động tính toán — vui lòng chỉ chỉnh sửa tại tab gốc DonHang / Cần hỗ trợ!"
        for ws in (overview_ws, pending_order_ws, processing_order_ws, done_order_ws, open_support_ws):
            guard_requests.append(_warn_protect_sheet(ws, auto_tab_msg))

        order_warn_msg = "Xác nhận trước khi sửa hoặc xóa dữ liệu đơn hàng gốc / mã đơn!"
        guard_requests.append(_warn_protect_range(order_ws, start_row=0, end_row=1, start_col=0, end_col=len(ORDER_SHEET_HEADERS), description=order_warn_msg))
        guard_requests.append(_warn_protect_range(order_ws, start_row=1, end_row=1000, start_col=0, end_col=8, description=order_warn_msg))
        guard_requests.append(_warn_protect_range(order_ws, start_row=1, end_row=1000, start_col=9, end_col=10, description=order_warn_msg))

        support_warn_msg = "Xác nhận trước khi sửa hoặc xóa dữ liệu phiếu hỗ trợ gốc / mã phiếu!"
        guard_requests.append(_warn_protect_range(support_ws, start_row=0, end_row=1, start_col=0, end_col=len(SUPPORT_SHEET_HEADERS), description=support_warn_msg))
        guard_requests.append(_warn_protect_range(support_ws, start_row=1, end_row=1000, start_col=0, end_col=6, description=support_warn_msg))
        guard_requests.append(_warn_protect_range(support_ws, start_row=1, end_row=1000, start_col=7, end_col=8, description=support_warn_msg))

        try:
            sh.batch_update({"requests": guard_requests})
            protected_ranges_applied = sum(1 for r in guard_requests if "addProtectedRange" in r)
        except Exception as exc:
            logger.warning("Could not apply warning-only protected ranges: %s", exc)

    return {
        "spreadsheet_title": getattr(sh, "title", ""),
        "tabs": [ws.title for ws in ordered_tabs],
        "backfilled_support_ids": backfilled_support_ids,
        "protected_ranges_applied": protected_ranges_applied,
        "staff_options": staff_options,
        "order_headers": ORDER_SHEET_HEADERS,
        "support_headers": SUPPORT_SHEET_HEADERS,
    }
