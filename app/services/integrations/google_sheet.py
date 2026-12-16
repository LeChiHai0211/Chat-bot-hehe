"""Google Sheets & Webhook order sink implementations and LangChain order tool."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import threading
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


def _is_retryable_sink_error(exc: BaseException) -> bool:
    msg = str(exc).lower()
    if any(tok in msg for tok in ("401", "403", "404", "invalid", "permission", "worksheetnotfound", "not found")):
        return False
    return True


class GoogleSheetOrderSink(OrderSink):
    """Google Sheets order sink preserving 9 legacy columns and adding column 10 MaDonHang."""

    ORDER_ID_HEADER = "MaDonHang"

    def __init__(self, *, sheet_id: str, credentials_path: str) -> None:
        self._sheet_id = sheet_id
        self._credentials_path = credentials_path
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
        cred_file = Path(self._credentials_path)
        if not self._sheet_id or not cred_file.exists():
            return None, "Thiếu GOOGLE_SHEET_ID hoặc credentials.json."

        import gspread

        gc = gspread.service_account(filename=str(cred_file))
        sh = gc.open_by_key(self._sheet_id)
        try:
            ws = sh.worksheet("DonHang")
            return ws, None
        except gspread.exceptions.WorksheetNotFound:
            available = [s.title for s in sh.worksheets()]
            return None, f"Không tìm thấy tab 'DonHang' (các tab hiện có: {', '.join(available)})."

    def _find_order_id_col(self, worksheet: Any) -> int | None:
        """Return 1-based column index for MaDonHang, adding header at col 10 if safe."""
        if not hasattr(worksheet, "row_values"):
            return None
        try:
            headers = [str(h).strip() for h in worksheet.row_values(1)]
        except Exception:
            return None

        for idx, name in enumerate(headers, start=1):
            if name.lower() in {"madonhang", "order_id", "ma don hang"}:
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

            col_idx = self._find_order_id_col(ws)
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
            row_data = [
                now_str,
                str(order_payload.get("customer_name", "")).strip(),
                f"'{phone}" if not phone.startswith("'") else phone,
                str(order_payload.get("address", "")).strip(),
                str(order_payload.get("product_name", "")).strip(),
                int(order_payload.get("quantity", 1)),
                str(order_payload.get("total_amount", "")).strip(),
                str(order_payload.get("payment_method", "")).strip() or "Chưa xác định",
                "Mới",
            ]
            if order_id:
                row_data.append(order_id)
            ws.append_row(row_data, value_input_option="USER_ENTERED")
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


def build_order_tool(settings: Settings) -> BaseTool | None:
    """Build the Google Sheet order creation tool when enabled and configured."""
    if not settings.enable_google_sheet:
        return None
    if not settings.google_sheet_id or not settings.google_credentials_path:
        return None
    credentials_path = Path(settings.google_credentials_path)
    if not credentials_path.exists():
        logger.warning(
            "Google Sheet integration enabled, but credentials file was not found at %s",
            credentials_path,
        )
        return None

    sink = GoogleSheetOrderSink(
        sheet_id=settings.google_sheet_id,
        credentials_path=str(credentials_path),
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
