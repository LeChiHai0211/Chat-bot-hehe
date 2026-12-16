from __future__ import annotations

import base64
import binascii
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from langchain_core.tools import BaseTool, tool

from app.config import Settings
from app.services.validators import validate_address, validate_phone_number

logger = logging.getLogger(__name__)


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

    try:
        decoded = base64.b64decode(cleaned, validate=True).decode("utf-8")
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

    sheet_id = settings.google_sheet_id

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

        try:
            import gspread

            gc = _open_gspread_client(gspread, cred_dict, credentials_path)
            sh = gc.open_by_key(sheet_id)
            try:
                worksheet = sh.worksheet("DonHang")
            except gspread.exceptions.WorksheetNotFound:
                available = [ws.title for ws in sh.worksheets()]
                logger.warning("Worksheet 'DonHang' not found. Available: %s", available)
                return (
                    "LỖI HỆ THỐNG: Không tìm thấy tab 'DonHang' trong Google Sheet "
                    f"(các tab hiện có: {', '.join(available)})."
                )

            now_str = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
            row_data = [
                now_str,
                customer_name.strip(),
                f"'{phone_res.normalized}",
                address.strip(),
                product_name.strip(),
                int(quantity),
                str(total_amount).strip(),
                payment_method.strip() or "Chưa xác định",
                "Mới",
            ]
            worksheet.append_row(row_data, value_input_option="USER_ENTERED")
            logger.info("Created order in Google Sheet for %s", customer_name.strip())
            return "THÀNH CÔNG: Đã ghi đơn hàng vào hệ thống với trạng thái Mới."
        except Exception as exc:
            logger.exception("Failed to append order to Google Sheet")
            return f"LỖI HỆ THỐNG: Không thể ghi vào Sheet ({exc})."

    return create_order_in_sheet


SUPPORT_SHEET_HEADERS = [
    "Thời gian",
    "Mã khách",
    "Mã hội thoại",
    "Kênh",
    "Lý do",
    "Nội dung & tóm tắt",
    "Trạng thái",
]


def append_support_request_to_sheet(
    settings: Settings,
    *,
    user_id: str,
    conversation_id: str,
    channel: str,
    reason_label: str,
    content_and_summary: str,
    status: str = "Chờ xử lý",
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
        row_data = [
            now_str,
            user_id,
            conversation_id,
            channel,
            reason_label,
            content_and_summary,
            status,
        ]
        worksheet.append_row(row_data, value_input_option="RAW")
        return (True, "")
    except Exception as exc:
        logger.exception("Failed to append support request to Google Sheet")
        return (False, str(exc))
