import logging
from datetime import datetime
from pathlib import Path

from langchain_core.tools import BaseTool, tool

from app.config import Settings
from app.services.validators import validate_address, validate_phone_number

logger = logging.getLogger(__name__)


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

    sheet_id = settings.google_sheet_id
    cred_file = str(credentials_path)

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

            gc = gspread.service_account(filename=cred_file)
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
