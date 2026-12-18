import logging
import re
from datetime import datetime
from pathlib import Path

from langchain_core.tools import BaseTool, tool

from app.config import Settings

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
    ) -> str:
        """
        Ghi đơn hàng mới vào Google Sheet sau khi khách hàng đã xem tóm tắt và xác nhận đồng ý đặt đơn.
        Chỉ gọi hàm này khi khách đã xác nhận đồng ý.
        """
        clean_phone = re.sub(r"[\s\.\-]", "", str(phone_number))
        if not re.fullmatch(r"0\d{9}", clean_phone):
            return (
                f"LỖI: Số điện thoại '{phone_number}' chưa hợp lệ "
                "(phải bắt đầu bằng số 0 và có đúng 10 chữ số). "
                "Hãy yêu cầu khách nhập lại số điện thoại đủ 10 số."
            )

        try:
            import gspread

            gc = gspread.service_account(filename=cred_file)
            sh = gc.open_by_key(sheet_id)
            try:
                worksheet = sh.worksheet("Đơn Hàng")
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
                f"'{clean_phone}",
                address.strip(),
                product_name.strip(),
                int(quantity),
                str(total_amount).strip(),
                "Mới",
            ]
            worksheet.append_row(row_data, value_input_option="USER_ENTERED")
            logger.info("Created order in Google Sheet for %s", customer_name.strip())
            return "THÀNH CÔNG: Đã ghi đơn hàng vào hệ thống với trạng thái Mới."
        except Exception as exc:
            logger.exception("Failed to append order to Google Sheet")
            return f"LỖI HỆ THỐNG: Không thể ghi vào Sheet ({exc})."

    return create_order_in_sheet

def build_support_tool(settings: Settings, user_id: str = "") -> BaseTool | None:
    """Build the Google Sheet support ticket tool when enabled and configured."""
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
    default_user_id = str(user_id).strip()

    @tool
    def create_support_ticket(
        customer_issue: str,
        customer_contact: str = "",
        reason: str = "Cần nhân viên hỗ trợ",
    ) -> str:
        """
        Ghi yêu cầu cần nhân viên tư vấn hỗ trợ vào tab 'Báo Đơn Hàng Cần Hỗ Trợ Cho Nhân Viên' trên Google Sheet.
        CHỈ gọi khi: (1) khách đòi gặp nhân viên thật, (2) khách khiếu nại/phàn nàn, (3) khách hỏi xác minh ưu đãi ngoài bảng,
        hoặc (4) khách hỏi sản phẩm/đơn hàng/chính sách CỦA SIÊU THỊ DT nhưng kho kiến thức không có thông tin.
        TUYỆT ĐỐI KHÔNG gọi cho yêu cầu ngoài lề (làm thơ, giải toán, viết code, hỏi đáp chung không liên quan DT Food).
        """
        try:
            import gspread

            gc = gspread.service_account(filename=cred_file)
            sh = gc.open_by_key(sheet_id)
            worksheet = None
            for tab_name in ("Báo Đơn Hàng Cần Hỗ Trợ Cho Nhân Viên", "Cần Hỗ Trợ", "CanHoTro"):
                try:
                    worksheet = sh.worksheet(tab_name)
                    break
                except gspread.exceptions.WorksheetNotFound:
                    continue

            if worksheet is None:
                available = [ws.title for ws in sh.worksheets()]
                logger.warning("Support worksheet not found. Available: %s", available)
                return (
                    "LỖI HỆ THỐNG: Không tìm thấy tab 'Cần Hỗ Trợ' trong Google Sheet "
                    f"(các tab hiện có: {', '.join(available)})."
                )

            now_str = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
            contact = customer_contact.strip() or default_user_id or "Chưa cung cấp"
            row_data = [
                now_str,
                contact,
                reason.strip(),
                customer_issue.strip(),
                "Chờ xử lý",
            ]
            worksheet.append_row(row_data, value_input_option="USER_ENTERED")
            logger.info("Created support ticket in Google Sheet for %s", contact)
            return "THÀNH CÔNG: Đã ghi nhận yêu cầu hỗ trợ với trạng thái Chờ xử lý."
        except Exception as exc:
            logger.exception("Failed to append support ticket to Google Sheet")
            return f"LỖI HỆ THỐNG: Không thể ghi phiếu hỗ trợ vào Sheet ({exc})."

    return create_support_ticket
