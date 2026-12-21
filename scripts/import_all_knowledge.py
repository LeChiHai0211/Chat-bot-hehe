"""Import company policies, products, and FAQs into the Knowledge API using openpyxl."""

from __future__ import annotations

import argparse
import math
import os
from pathlib import Path
import sys

from openpyxl import load_workbook
import requests

DEFAULT_FAQ_FILE = "FAQ_DTFood_Cleaned.xlsx"
DEFAULT_FAQ_SHEET = "FAQ_Sach"
DEFAULT_API_URL = "http://localhost:8000/v1/knowledge"
DEFAULT_TIMEOUT = 180


def load_dotenv_file(env_path: Path = Path(".env")) -> None:
    """Load simple KEY=VALUE pairs from .env without overriding existing env vars."""
    if not env_path.exists():
        return
    for raw in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def build_headers(api_key: str) -> dict[str, str]:
    if not api_key:
        raise SystemExit(
            "Thiếu APP_API_KEY. Hãy đặt trong biến môi trường / file .env hoặc truyền --api-key."
        )
    return {
        "X-API-Key": api_key,
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json; charset=utf-8",
    }


def clean_val(val: object) -> str:
    if val is None:
        return ""
    if isinstance(val, float) and math.isnan(val):
        return ""
    s = str(val).strip()
    if s.endswith(".0") and s[:-2].isdigit():
        s = s[:-2]
    return "" if s.lower() == "nan" else s


def build_company_and_policies() -> list[dict]:
    items = [
        {
            "title": "Thông tin doanh nghiệp & Kênh liên hệ Công ty Cổ phần DT Food",
            "category": "company_info",
            "tags": ["company_info", "dtfood", "lien-he"],
            "content": (
                "Tên doanh nghiệp: Công ty Cổ phần DT FOOD (thuộc DT & T Group; tài liệu chính sách website cũng ghi nhận Công ty TNHH DT Food)\n"
                "Mã số thuế (MST): 4201794039 (Vốn điều lệ: 20.000.000.000 VNĐ)\n"
                "Người đại diện pháp luật: Ông Nguyễn Quang Duy — Tổng Giám đốc (CTKM T12/2026 phê duyệt bởi Ông Nguyễn Xuân Du)\n"
                "Trụ sở chính: KCN Đắc Lộc, xã Vĩnh Phương, TP. Nha Trang, tỉnh Khánh Hòa\n"
                "Nhà máy sản xuất: Nhà máy Yến sào Duy Trang, Phường Bắc Nha Trang, Tỉnh Khánh Hòa\n"
                "Địa chỉ quản lý thông tin website Dtvietnam.com: Thôn Lương Hòa, X. Vĩnh Lương, TP. Nha Trang, Khánh Hòa\n"
                "Hotline CSKH & Đặt hàng: (0258) 6 53 54 55 — 0833 83 11 83\n"
                "Phòng Kinh doanh (PKD): 0833.41.6868\n"
                "Hotline Kiểm hàng & Bảo mật (Dtvietnam.com): 0258.222.6999\n"
                "Website: sieuthidt.com và Dtvietnam.com\n"
                "Email: dtvietnam.k@gmail.com (Kinh doanh) | info@dtvietnam.com (Hỗ trợ/Bảo mật)\n"
                "Tài khoản ngân hàng:\n"
                "- Kênh Bảng giá/CTKM T12/2026: STK 56766666678 — NH Vietcombank (VCB) — CN Khánh Hòa (Công ty CP DT Food)\n"
                "- Kênh Chính sách website: STK 114808088888 — NH Vietinbank — CN Khánh Hòa (Công ty TNHH DT Food)"
            ),
        },
        {
            "title": "Chứng nhận An toàn thực phẩm & Tiêu chuẩn chất lượng DT Food",
            "category": "company_info",
            "tags": ["company_info", "chung-nhan", "chat-luong"],
            "content": (
                "Lĩnh vực hoạt động: Sản xuất và phân phối Yến sào Khánh Hòa (KhaNest, DTNest), Chè yến cao cấp, Rong nho tách nước Okinawa và Thạch/Nước trái cây dinh dưỡng.\n"
                "An toàn thực phẩm (ATTP): Giấy chứng nhận cơ sở đủ điều kiện ATTP do Sở NN&PTNT tỉnh Khánh Hòa cấp.\n"
                "Hệ thống quản lý chất lượng: Đạt chứng nhận ISO 9001:2015 (Số HT 3775), ISO 22000:2018 (Số HA 765) và HACCP Codex (Số HM 338) do Viện Nghiên cứu Phát triển Tiêu chuẩn Chất lượng (ISSQ) cấp.\n"
                "Chứng nhận Hữu cơ (Organic): Đạt TCVN 11041-1:2017 & TCVN 11041-10:2023 (Số 11/01/CN HC 041.26.01) do QUACERT cấp cho Công ty Cổ phần Rong biển DT Khánh Hòa (vùng nuôi 9,81 ha tại Ninh Hòa).\n"
                "Tiêu chuẩn xuất khẩu Hoa Kỳ: Đã hoàn tất đăng ký chứng nhận Cục Quản lý Thực phẩm và Dược phẩm Hoa Kỳ (FDA)."
            ),
        },
        {
            "title": "Tổng hợp Chương trình Khuyến mãi Tháng 12/2026 (01/12/2026 - 31/12/2026)",
            "category": "promotion",
            "tags": ["promotion", "promo-12-2026", "khuyen-mai"],
            "content": (
                "Thời gian áp dụng: Từ ngày 01/12/2026 đến hết ngày 31/12/2026.\n"
                "Phạm vi áp dụng: Kênh GT Toàn Quốc. Chương trình khuyến mãi và tích lũy tính doanh số trên giá chưa VAT.\n"
                "Chi tiết ưu đãi theo nhóm sản phẩm:\n"
                "- Nhóm 1 (Hũ lẻ 70ml KhaNest & DTNest: KN-YDP70, KN-YKT70, KN-YKC70, DT-YDP70, DT-YK70, DT-YKD70, DT-YTV70, DT-YDT70, DT-STK70): Mua 7 sản phẩm tặng 1 sản phẩm cùng mã hàng.\n"
                "- Nhóm 2 (Khay màng co DTNest: DT-YDP70C, DT-YK70C, DT-STK70C4): Mua 7 sản phẩm tặng 1 sản phẩm cùng mã hàng.\n"
                "- Nhóm 3 (Lốc 6 hũ KhaNest & DTNest: KN-YDP70L6, KN-YKT70L6, KN-YKC70L6, DT-YDP70L6, DT-YK70L6, DT-YTV70L6, DT-YDT70L6): Mua 7 sản phẩm tặng 1 sản phẩm cùng mã hàng.\n"
                "- Nhóm 4 (Hộp quà 6 hũ KhaNest & DTNest: KN-YDP70HQ, DT-YDP70HQ, DT-YK70HQ, DT-YKD70HQ, DT-YTV70HQ, DT-YDT70HQ): Mua 5 sản phẩm tặng 1 sản phẩm cùng mã hàng.\n"
                "- Nhóm 5 (Yến tươi thố 800g DT-YT800): Mua 3 sản phẩm tặng 1 sản phẩm cùng mã hàng.\n"
                "- Nhóm 6 (Okinawa Rong nho tách nước: DT-RT100, DT-RH100, DT-RH240): Mua 6 sản phẩm tặng 1 sản phẩm cùng mã hàng.\n"
                "- Nhóm 7 (Thạch rong nho: TTRN, TTRN500, TTRN1000): Mua 4 sản phẩm tặng 1 sản phẩm cùng mã hàng.\n"
                "- Nhóm 8 (Thạch mềm rong nho 4 vị TM4V & Nước trái cây Baby Joy BJ5V): Mua 01 hộp tặng 2 gói cùng loại.\n"
                "- Nhóm 9 (Chè Yến chén 140ml: CYRN, CYNV): Mua 07 sản phẩm tặng 01 sản phẩm cùng mã hàng.\n"
                "- Nhóm 10 (Hộp chè yến cao cấp: HCYTT, CYH4, CYH2): Mua 05 sản phẩm tặng 01 sản phẩm cùng mã hàng.\n"
                "- Lưu ý: Các mã bổ sung dòng Nhân sâm (DT-YS70, BDT-YS702T1, DT-YS70HQ) hiện chưa nằm trong bảng CTKM T12/2026."
            ),
        },
        {
            "title": "Chính sách Thanh toán Công ty Cổ phần DT Food",
            "category": "policy",
            "tags": ["policy", "thanh-toan"],
            "content": (
                "DT Food áp dụng 3 hình thức thanh toán linh hoạt:\n"
                "1. Tiền mặt trực tiếp: Khách hàng mua và thanh toán trực tiếp tại địa điểm kinh doanh/cửa hàng của công ty.\n"
                "2. Thanh toán khi nhận hàng (COD): Khách hàng kiểm tra hàng tại nhà và thanh toán tiền mặt cho nhân viên giao nhận.\n"
                "3. Chuyển khoản trước: Chuyển khoản vào STK 56766666678 (NH Vietcombank — CN Khánh Hòa, Công ty CP DT Food) hoặc STK 114808088888 (NH Vietinbank — CN Khánh Hòa, Công ty TNHH DT Food), nội dung ghi rõ Số điện thoại hoặc Số đơn hàng. Khách mua sỉ thanh toán theo hợp đồng."
            ),
        },
        {
            "title": "Chính sách Vận chuyển, Đóng gói & Miễn phí vận chuyển (Freeship)",
            "category": "policy",
            "tags": ["policy", "van-chuyen", "freeship"],
            "content": (
                "Thời gian xử lý & Giao hàng: Xử lý đơn trong vòng 24 giờ. Giao nội thành (Nha Trang, TP.HCM, Hà Nội) từ 24h–48h làm việc; các tỉnh/thành phố khác từ 3–5 ngày làm việc.\n"
                "Quy chuẩn đóng gói: Hũ thủy tinh (70ml, 140ml) bọc mút xốp nổ (bubble wrap) từng hũ trong thùng carton 5 lớp dán nhãn 'Hàng dễ vỡ'. Yến tươi thố 800g (DT-YT800, bảo quản < 0°C) đóng thùng xốp cách nhiệt kèm đá gel giữ nhiệt 36–48h.\n"
                "Hạn mức Miễn phí vận chuyển (Freeship):\n"
                "- Khách bán lẻ: Freeship toàn quốc với đơn từ 500.000 VNĐ trở lên HOẶC mua từ 02 Lốc/Khay/Hộp quà trở lên (đơn dưới ngưỡng tính phí thực tế theo đơn vị vận chuyển).\n"
                "- Khách sỉ/Đại lý: Freeship 100% từ 02 Thùng trở lên (đến kho nội thành hoặc ra Chành xe liên tỉnh); đơn dưới 02 Thùng hỗ trợ 50% cước.\n"
                "Trách nhiệm hư hỏng vận chuyển: Nếu hàng hư hỏng do vận chuyển, công ty đứng ra giải quyết đổi trả hoàn phí cho khách và tự làm việc đền bù với đối tác vận chuyển."
            ),
        },
        {
            "title": "Chính sách Kiểm hàng & Đổi trả, Bảo hành (Video Unboxing 48h)",
            "category": "policy",
            "tags": ["policy", "kiem-hang", "doi-tra", "bao-hanh"],
            "content": (
                "Chính sách Kiểm hàng: Khách được mở gói kiểm tra đúng mẫu mã, số lượng trước khi thanh toán (không hỗ trợ dùng thử). Nếu nhân viên giao hàng từ chối cho kiểm, gọi hotline 0258.222.6999. Không dùng vật sắc nhọn rạch gói hàng; nếu không ưng ý và từ chối nhận hàng, khách thanh toán phí hoàn hàng tương đương phí ship đơn đã đặt.\n"
                "Điều kiện đổi trả / hoàn tiền 100%: Sản phẩm bể vỡ, móp méo, rò rỉ khi vận chuyển; lỗi kỹ thuật nhà sản xuất (phồng nắp, biến màu, mùi lạ trước HSD); giao sai SKU, sai số lượng hoặc thiếu quà tặng.\n"
                "Điều kiện từ chối bảo hành: Hư hỏng do va đập từ phía khách, bong tem mác nhà sản xuất hoặc rách hỏng khi mở kiện bằng vật sắc nhọn.\n"
                "Quy trình Video Unboxing 48h:\n"
                "- Bước 1: Quay Video mở kiện hàng rõ mã vận đơn, tem niêm phong và tình trạng sản phẩm.\n"
                "- Bước 2: Gửi Video/ảnh về Hotline/Zalo CSKH trong vòng 48 giờ kể từ khi nhận hàng.\n"
                "- Bước 3: CSKH xác nhận đổi mới trong 24h (hoàn tiền 100% trong 3–5 ngày làm việc, DT FOOD chịu 100% phí ship 2 chiều).\n"
                "Thời hạn chung theo chính sách website: Đổi trả trong 02 ngày làm việc (nguyên tem mác); thông báo thiếu phụ kiện/bể vỡ trong 48h; gửi chuyển trả trong 14 ngày; hoàn phí chuyển khoản trong 07 ngày làm việc; giải quyết khiếu nại tối đa 03 ngày làm việc."
            ),
        },
        {
            "title": "Chính sách Bảo mật thông tin khách hàng",
            "category": "policy",
            "tags": ["policy", "bao-mat"],
            "content": (
                "Cam kết bảo mật: Dtvietnam.com / DT Food cam kết không bán, chia sẻ hoặc cho thuê thông tin cá nhân khách hàng cho bên thứ ba.\n"
                "Thông tin thu thập: Họ tên, địa chỉ, số điện thoại, email và chi tiết đơn hàng nhằm phục vụ xử lý đơn, giao nhận và chăm sóc khách hàng.\n"
                "Chỉnh sửa & Xóa dữ liệu: Thông tin chỉ xóa khi khách hàng gửi yêu cầu qua email info@dtvietnam.com hoặc liên hệ Hotline 0258.222.6999."
            ),
        },
    ]
    for it in items:
        it["item_type"] = "document"
        it["source"] = "Tong_hop_tai_lieu_thong_tin_T12_2026.docx"
        it["is_active"] = True
    return items


def build_products() -> list[dict]:
    # Thông tin chi tiết theo dòng sản phẩm từ Mục II
    line_details = {
        "KN-YDP": ("KhaNest (3,6g yến tươi/hũ 70ml)", "Nước, Sợi yến tươi 3,6g, Đường phèn 5,4g, Rong nho 250mg, Calci lactat, phụ gia an toàn.", "Lắc nhẹ trước khi uống, dùng trực tiếp 1–2 hũ/ngày, ngon hơn khi uống lạnh. Bảo quản ngăn mát hoặc nơi khô ráo thoáng mát.", "Người trưởng thành, người cao tuổi, người mới ốm dậy cần bồi bổ sức khỏe hằng ngày."),
        "KN-YKT": ("KhaNest (3,6g yến tươi/hũ 70ml)", "Nước, Sợi yến tươi 3,6g, Đường phèn, Rong nho 250mg, Lysine 40mg, Taurine 40mg.", "Dùng 1–2 hũ/ngày (không vượt quá 200mg Taurine/ngày cho trẻ). Bảo quản nơi thoáng mát hoặc ngăn mát.", "Trẻ em từ 1 tuổi trở lên, đặc biệt trẻ biếng ăn, kém hấp thu, chậm phát triển."),
        "KN-YKC": ("KhaNest (3,6g yến tươi/hũ 70ml)", "Nước, Sợi yến tươi 3,6g, Đường phèn, Rong nho 250mg, Canxi 35mg.", "Trẻ 3–12 tuổi khuyên dùng 2 lọ/ngày hỗ trợ nhu cầu Canxi. Bảo quản nơi khô ráo thoáng mát hoặc giữ lạnh.", "Trẻ em giai đoạn phát triển chiều cao (3–12 tuổi), trẻ vận động nhiều cần bổ sung Canxi."),
        "DT-YDP": ("DTNest Thượng hạng (6g yến tươi/hũ 70ml)", "Nước, Sợi yến tươi 6g, Đường phèn 6g, Rong nho 250mg.", "Uống 1 hũ/ngày, lắc nhẹ, ngon hơn khi uống lạnh. Bảo quản lạnh hoặc nơi khô ráo thoáng mát.", "Mọi đối tượng, nhân viên văn phòng, người cần phục hồi sức khỏe hoặc làm quà biếu."),
        "DT-YK": ("DTNest Thượng hạng (6g yến tươi/hũ 70ml)", "Nước, Sợi yến tươi 6g, Đường phèn, Rong nho 250mg, Taurine 35mg, Lysine 35mg.", "Dùng 1 hũ/ngày, lắc đều trước khi uống. Bảo quản lạnh hoặc nơi thoáng mát.", "Trẻ em từ 1 tuổi trở lên cần tăng năng lượng, miễn dịch và trí não."),
        "DT-YKD": ("DTNest Thượng hạng Không đường (6g yến tươi/hũ 70ml)", "Nước, Sợi yến tươi 6g, Đường ăn kiêng Isomalt 0,6g, Rong nho 250mg, Acesulfam kali.", "Uống trực tiếp 1 hũ/ngày, ngon hơn khi uống lạnh. Tránh ánh nắng trực tiếp.", "Người tiểu đường, người ăn kiêng đường, người giảm cân giữ dáng."),
        "DT-YTV": ("DTNest Thượng hạng Tứ vị (6g yến tươi/hũ 70ml)", "Nước, Sợi yến tươi 6g, Đường phèn, Long nhãn 1,1g, Hạt sen 0,5g, Kỷ tử 0,4g, Đông trùng hạ thảo 0,07g, Rong nho 250mg.", "Lắc nhẹ trước khi dùng, ngon hơn khi uống lạnh. Bảo quản thoáng mát hoặc ngăn mát.", "Người mất ngủ, căng thẳng thần kinh, người thích vị thảo mộc truyền thống."),
        "DT-YDT": ("DTNest Thượng hạng Đông trùng hạ thảo (6g yến tươi/hũ 70ml)", "Nước, Sợi yến tươi 6g, Đường phèn, Đông trùng hạ thảo 0,2g, Rong nho 250mg.", "Uống 1 hũ/ngày vào buổi sáng khi bụng đói hoặc trước khi ngủ. Bảo quản lạnh hoặc thoáng mát.", "Nam giới cần tăng sinh lực, người mới phẫu thuật/ốm nặng, người lớn tuổi."),
        "DT-STK": ("DTNest Thượng hạng Sữa yến trẻ em (6g yến tươi/hũ 70ml)", "Nước, Sợi yến tươi 6g, Bột sữa 7% (Whole milk, Premium Creamer), Đường phèn, Taurin 50mg, Canxi 30mg.", "Khuyên dùng 1 hũ/ngày, uống trực tiếp, lắc nhẹ. Giữ lạnh hoặc nơi khô ráo thoáng mát.", "Trẻ em biếng ăn, nhẹ cân cần bổ sung dinh dưỡng từ yến sào và sữa."),
        "DT-YS": ("DTNest Thượng hạng Nhân sâm (6g yến tươi/hũ 70ml)", "Nước, Sợi yến tươi 6g, Chiết xuất Nhân sâm chuẩn hóa, Đường phèn, Rong nho 250mg.", "Dùng 1 hũ/ngày vào buổi sáng hoặc đầu giờ chiều, lắc kỹ. Bảo quản nơi khô ráo, tránh nhiệt độ cao.", "Người suy nhược cơ thể, làm việc trí óc căng thẳng, người cao tuổi."),
        "DT-YT800": ("DTNest Yến tươi thố 800g", "Sợi yến tươi nguyên chất 20%, Nước, Chất làm dày an toàn.", "Rã đông tự nhiên, chưng cách thủy 15–20 phút với đường phèn, táo đỏ. Cấp đông nghiêm ngặt dưới 0°C.", "Gia đình tự chưng tại nhà, nhà hàng cao cấp, spa, quà biếu giá trị."),
        "RONG_NHO": ("Okinawa Rong nho tách nước Hữu cơ", "Rong nho tách nước (90%), Nước muối bão hòa (10%). Không chất bảo quản độc hại.", "Ngâm nước sạch 3 phút cho nở tươi, rửa lại 2–3 lần, ngâm đá lạnh 2–3 phút ăn kèm xốt mè rang/sushi (không xào nấu nóng). Bảo quản khô ráo (6 tháng) hoặc ngăn mát 0–4°C (12 tháng).", "Người ăn chay, ăn diet/clean eating, gia đình làm salad/rau xanh hằng ngày."),
        "TM4V": ("Okinawa Thạch mềm rong nho 4 vị", "Nước ép trái cây cô đặc (75%), Chiết xuất rong nho (5%), Đường phèn (5%), Canxi (700mg), Vitamin D3 (20 IU), Bột Konjac.", "Xé bao bì ăn trực tiếp, ngon hơn khi để lạnh. Bảo quản nơi khô ráo, thoáng mát.", "Trẻ em, học sinh, giới trẻ thích ăn vặt dinh dưỡng bổ sung Canxi & Vitamin D3."),
        "THACH_THANH": ("Thạch thanh rong nho", "Chiết xuất rong nho biển tự nhiên, nước ép trái cây (dâu, xoài, táo...), đường phèn, agar, khoáng chất.", "Ăn trực tiếp, ngon hơn khi ăn lạnh. Bảo quản nơi khô ráo thoáng mát.", "Mọi lứa tuổi, đặc biệt trẻ em cần bổ sung chất xơ tự nhiên từ biển."),
        "BJ5V": ("Baby Joy - Nước trái cây yến sào rong nho (5 vị)", "Nước ép trái cây tươi 5 vị (Dâu, Dưa lưới, Xoài, Vải, Việt quất), Chiết xuất yến sào, Chiết xuất rong nho biển, Canxi, Vitamin C.", "Uống trực tiếp 1–2 hộp/ngày, lắc nhẹ, ngon hơn khi uống lạnh. Bảo quản khô ráo hoặc giữ lạnh.", "Trẻ em mầm non và tiểu học, giải khát dinh dưỡng thay thế nước ngọt có gas."),
        "CYRN": ("Chè Yến Rong Nho 140ml (12g yến tươi)", "Nước, Sợi yến tươi 12g, Rong nho tươi 12g, Đường phèn, Chlorophyllins.", "Dùng trực tiếp, ngon nhất khi dùng lạnh. Bảo quản ngăn mát tủ lạnh hoặc nơi mát mẻ.", "Phụ nữ dưỡng nhan, làm đẹp da, người thích món ăn vặt giải nhiệt sức khỏe."),
        "CYNV": ("Chè Yến Ngũ Vị 140ml (12g yến tươi)", "Nước, Sợi yến tươi 12g, Đường phèn, Rong nho 3g, Táo đỏ 3g, Long nhãn 1,1g, Hạt sen 0,5g, Kỷ tử 0,4g.", "Mở nắp dùng ngay, ngon hơn khi ăn lạnh. Bảo quản lạnh hoặc nơi thoáng mát.", "Người cao tuổi, người cần bồi bổ sức khỏe, quà biếu tặng tinh tế."),
        "HOP_CHE_YEN": ("Hộp Chè Yến Cao Cấp (12g yến tươi/chén 140ml)", "Kết hợp chén Chè yến Rong nho (12g yến) và Chè yến Ngũ vị (12g yến).", "Thưởng thức trực tiếp, ngon nhất khi để lạnh. Bảo quản thoáng mát hoặc giữ lạnh.", "Doanh nghiệp tặng đối tác, quà biếu lễ Tết, sự kiện sang trọng."),
    }

    def get_detail(sku: str):
        for prefix in sorted(
            ["KN-YDP", "KN-YKT", "KN-YKC", "DT-YDP", "DT-YK", "DT-YKD", "DT-YTV", "DT-YDT", "DT-STK", "DT-YS"],
            key=len,
            reverse=True,
        ):
            if sku.startswith(prefix) or sku.startswith("B" + prefix):
                return line_details[prefix]
        if sku == "DT-YT800":
            return line_details["DT-YT800"]
        if sku in ("DT-RT100", "DT-RH100", "DT-RH240"):
            return line_details["RONG_NHO"]
        if sku == "TM4V":
            return line_details["TM4V"]
        if sku in ("TTRN", "TTRN500", "TTRN1000"):
            return line_details["THACH_THANH"]
        if sku == "BJ5V":
            return line_details["BJ5V"]
        if sku == "CYRN":
            return line_details["CYRN"]
        if sku == "CYNV":
            return line_details["CYNV"]
        return line_details["HOP_CHE_YEN"]

    # (SKU, Barcode, Tên sản phẩm, Quy cách, Giá chưa VAT, Giá bán lẻ có VAT, Giá thùng VAT, Khuyến mãi T12/2026)
    catalog = [
        ("KN-YDP70", "8938548844140", "KhaNest - Yến chưng đường phèn 70ml", "90 Hũ/Thùng", "34.259 VNĐ", "37.000 VNĐ", "3.330.000 VNĐ", "Mua 7 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("KN-YKT70", "8938548844201", "KhaNest - Yến chưng dành cho trẻ em Taurin + Lysine 70ml", "90 Hũ/Thùng", "35.185 VNĐ", "38.000 VNĐ", "3.420.000 VNĐ", "Mua 7 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("KN-YKC70", "8938548844171", "KhaNest - Yến chưng dành cho trẻ em Canxi 70ml", "90 Hũ/Thùng", "35.185 VNĐ", "38.000 VNĐ", "3.420.000 VNĐ", "Mua 7 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("DT-YDP70", "8938548844010", "DTNest - Yến chưng đường phèn 70ml", "60 Hũ/Thùng", "41.667 VNĐ", "45.000 VNĐ", "2.700.000 VNĐ", "Mua 7 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("DT-YK70", "8938548844041", "DTNest - Yến chưng dành cho trẻ em 70ml", "60 Hũ/Thùng", "42.593 VNĐ", "46.000 VNĐ", "2.760.000 VNĐ", "Mua 7 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("DT-YKD70", "8938548844614", "DTNest - Yến chưng không đường 70ml", "60 Hũ/Thùng", "41.667 VNĐ", "45.000 VNĐ", "2.700.000 VNĐ", "Mua 7 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("DT-YTV70", "8938548844027", "DTNest - Yến chưng đường phèn tứ vị 70ml", "60 Hũ/Thùng", "46.296 VNĐ", "50.000 VNĐ", "3.000.000 VNĐ", "Mua 7 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("DT-YDT70", "8938548844058", "DTNest - Yến chưng đông trùng hạ thảo 70ml", "60 Hũ/Thùng", "55.556 VNĐ", "60.000 VNĐ", "3.600.000 VNĐ", "Mua 7 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("DT-STK70", "8938548844775", "DTNest - Sữa yến dành cho trẻ em 70ml", "60 Hũ/Thùng", "55.556 VNĐ", "60.000 VNĐ", "3.600.000 VNĐ", "Mua 7 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("DT-YDP70C", "8938548844638", "DTNest - Khay màng co yến chưng đường phèn (6 hũ)", "18 Khay/Thùng", "235.185 VNĐ", "254.000 VNĐ", "4.572.000 VNĐ", "Mua 7 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("DT-YK70C", "8938548844645", "DTNest - Khay màng co yến chưng dành cho trẻ em (6 hũ)", "18 Khay/Thùng", "246.296 VNĐ", "266.000 VNĐ", "4.788.000 VNĐ", "Mua 7 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("DT-STK70C4", "8936150493718", "DTNest - Khay màng co yến sữa dành cho trẻ em (4 hũ)", "27 Khay/Thùng", "212.963 VNĐ", "230.000 VNĐ", "6.210.000 VNĐ", "Mua 7 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("KN-YDP70L6", "8938548844157", "KhaNest - Lốc Yến chưng đường phèn (6 hũ)", "16 Lốc/Thùng", "200.000 VNĐ", "216.000 VNĐ", "3.456.000 VNĐ", "Mua 7 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("KN-YKT70L6", "8938548844218", "KhaNest - Lốc Yến trẻ em Taurine + Lysine (6 hũ)", "16 Lốc/Thùng", "211.111 VNĐ", "228.000 VNĐ", "3.648.000 VNĐ", "Mua 7 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("KN-YKC70L6", "8938548844188", "KhaNest - Lốc Yến trẻ em Canxi (6 hũ)", "16 Lốc/Thùng", "211.111 VNĐ", "228.000 VNĐ", "3.648.000 VNĐ", "Mua 7 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("DT-YDP70L6", "8938548844089", "DTNest - Lốc Yến chưng đường phèn (6 hũ)", "20 Lốc/Thùng", "244.444 VNĐ", "264.000 VNĐ", "5.280.000 VNĐ", "Mua 7 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("DT-YK70L6", "8938548844065", "DTNest - Lốc Yến chưng dành cho trẻ em (6 hũ)", "20 Lốc/Thùng", "255.556 VNĐ", "276.000 VNĐ", "5.520.000 VNĐ", "Mua 7 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("DT-YTV70L6", "8938548844102", "DTNest - Lốc Yến chưng đường phèn tứ vị (6 hũ)", "20 Lốc/Thùng", "277.778 VNĐ", "300.000 VNĐ", "6.000.000 VNĐ", "Mua 7 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("DT-YDT70L6", "8938548844126", "DTNest - Lốc Yến đông trùng hạ thảo 70ml (6 hũ)", "20 Lốc/Thùng", "333.333 VNĐ", "360.000 VNĐ", "7.200.000 VNĐ", "Mua 7 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("KN-YDP70HQ", "8938548844164", "KhaNest - Hộp quà yến chưng đường phèn (6 hũ)", "8 Hộp/Thùng", "222.222 VNĐ", "240.000 VNĐ", "1.920.000 VNĐ", "Mua 5 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("DT-YDP70HQ", "8938548844096", "DTNest - Hộp quà yến chưng đường phèn (6 hũ)", "6 Hộp/Thùng", "268.519 VNĐ", "290.000 VNĐ", "1.740.000 VNĐ", "Mua 5 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("DT-YK70HQ", "8938548844072", "DTNest - Hộp quà yến chưng dành cho trẻ em (6 hũ)", "6 Hộp/Thùng", "274.074 VNĐ", "296.000 VNĐ", "1.776.000 VNĐ", "Mua 5 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("DT-YKD70HQ", "8938548844621", "DTNest - Hộp quà yến chưng không đường (6 hũ)", "6 Hộp/Thùng", "268.519 VNĐ", "290.000 VNĐ", "1.740.000 VNĐ", "Mua 5 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("DT-YTV70HQ", "8938548844119", "DTNest - Hộp quà yến chưng đường phèn tứ vị (6 hũ)", "6 Hộp/Thùng", "296.296 VNĐ", "320.000 VNĐ", "1.920.000 VNĐ", "Mua 5 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("DT-YDT70HQ", "8938548844133", "DTNest - Hộp quà yến đông trùng hạ thảo (6 hũ)", "6 Hộp/Thùng", "351.852 VNĐ", "380.000 VNĐ", "2.280.000 VNĐ", "Mua 5 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("DT-YT800", "8938548844386", "DTNest - Yến tươi thố 800g", "18 Thố/Thùng", "1.111.111 VNĐ", "1.200.000 VNĐ", "21.600.000 VNĐ", "Mua 3 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("DT-RT100", "8936150492964", "Okinawa - Rong nho tách nước (Gói zip 100g)", "50 Túi/Thùng", "64.815 VNĐ", "70.000 VNĐ", "3.500.000 VNĐ", "Mua 6 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("DT-RH100", "8938505713038", "Okinawa - Rong nho tách nước 100gr (Hộp 5 gói)", "60 Hộp/Thùng", "78.704 VNĐ", "85.000 VNĐ", "5.100.000 VNĐ", "Mua 6 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("DT-RH240", "8938505713045", "Okinawa - Rong nho tách nước 240gr (Hộp 12 gói)", "40 Hộp/Thùng", "175.926 VNĐ", "190.000 VNĐ", "7.600.000 VNĐ", "Mua 6 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("TTRN", "8938548844706", "Thạch rong nho 3 vị (15 Cây/Hộp)", "28 Hộp/Thùng", "64.815 VNĐ", "70.000 VNĐ", "1.960.000 VNĐ", "Mua 4 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("TTRN500", "8936244910053", "Thạch thanh rong nho (500gr)", "20 Túi/Thùng", "55.556 VNĐ", "60.000 VNĐ", "1.200.000 VNĐ", "Mua 4 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("TTRN1000", "8938548844768", "Thạch thanh rong nho (1000gr)", "10 Túi/Thùng", "111.111 VNĐ", "120.000 VNĐ", "1.200.000 VNĐ", "Mua 4 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("TM4V", "8938548844607", "Thạch mềm rong nho 4 vị", "12 Hộp/Thùng", "200.000 VNĐ", "216.000 VNĐ", "2.592.000 VNĐ", "Mua 1 hộp tặng 2 gói cùng loại (áp dụng 01/12 - 31/12/2026)"),
        ("BJ5V", "8936244910015", "Baby Joy - Nước trái cây yến sào rong nho (5 vị)", "10 Hộp/Thùng", "277.778 VNĐ", "300.000 VNĐ", "3.000.000 VNĐ", "Mua 1 hộp tặng 2 gói cùng loại (áp dụng 01/12 - 31/12/2026)"),
        ("CYRN", "8938548844683", "Chè Yến Rong nho (chén 140ml)", "45 Chén/Thùng", "101.852 VNĐ", "110.000 VNĐ", "4.950.000 VNĐ", "Mua 7 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("CYNV", "8938548844676", "Chè Yến Ngũ vị (chén 140ml)", "45 Chén/Thùng", "101.852 VNĐ", "110.000 VNĐ", "4.950.000 VNĐ", "Mua 7 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("HCYTT", "8938548844690", "Hộp chè yến cao cấp Premium (2 rong nho, 2 ngũ vị)", "6 Hộp/Thùng", "555.556 VNĐ", "600.000 VNĐ", "3.600.000 VNĐ", "Mua 5 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("CYH4", "8938548844690", "Hộp chè yến cao cấp (2 rong nho, 2 ngũ vị)", "6 Hộp/Thùng", "444.444 VNĐ", "480.000 VNĐ", "2.880.000 VNĐ", "Mua 5 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("CYH2", "8936244910060", "Hộp 2 chè yến cao cấp (1 rong nho, 1 ngũ vị)", "12 Hộp/Thùng", "231.481 VNĐ", "250.000 VNĐ", "3.000.000 VNĐ", "Mua 5 sản phẩm tặng 1 sản phẩm cùng mã hàng (áp dụng 01/12 - 31/12/2026)"),
        ("DT-YS70", "8936150492810", "DTNest - Yến chưng đường phèn Nhân Sâm 70ml", "60 Hũ/Thùng", "48.148 VNĐ", "52.000 VNĐ", "3.120.000 VNĐ", "Mã bổ sung (chưa áp dụng CTKM T12/2026)"),
        ("BDT-YS702T1", "—", "DTNest - Nhân Sâm Bundle 2 tặng 1", "Bundle", "96.296 VNĐ", "104.000 VNĐ", "—", "Mã bổ sung (chưa áp dụng CTKM T12/2026)"),
        ("DT-YS70HQ", "—", "DTNest - Hộp quà Nhân Sâm 6 hũ", "Hộp quà 6 hũ", "300.000 VNĐ", "324.000 VNĐ", "—", "Mã bổ sung (chưa áp dụng CTKM T12/2026)"),
    ]

    products = []
    for sku, barcode, name, spec, no_vat, retail_vat, box_vat, promo in catalog:
        line_name, ingredients, usage, target = get_detail(sku)
        content = (
            f"Tên sản phẩm: {name}\n"
            f"Mã hàng (SKU): {sku} | Barcode: {barcode}\n"
            f"Dòng sản phẩm: {line_name}\n"
            f"Quy cách đóng gói: {spec}\n"
            f"Giá bán lẻ (đã bao gồm VAT): {retail_vat}\n"
            f"Giá chưa VAT: {no_vat} | Giá thùng (đã bao gồm VAT): {box_vat}\n"
            f"Khuyến mãi Tháng 12/2026: {promo}\n"
            f"Thành phần chính: {ingredients}\n"
            f"Đối tượng phù hợp: {target}\n"
            f"Hướng dẫn sử dụng & Bảo quản: {usage}"
        )
        products.append({
            "title": f"Sản phẩm & Bảng giá: {name} ({sku})",
            "content": content,
            "item_type": "document",
            "category": "product",
            "tags": ["product", "bang-gia", "promo-12-2026", sku.lower()],
            "source": "CTKM_T12_26_and_Tong_hop.docx",
            "is_active": True,
        })
    return products


def build_faqs(faq_file: Path, faq_sheet: str) -> list[dict]:
    wb = load_workbook(filename=faq_file, data_only=True, read_only=True)
    try:
        if faq_sheet not in wb.sheetnames:
            raise SystemExit(f"Không tìm thấy sheet '{faq_sheet}' trong {faq_file}.")
        ws = wb[faq_sheet]
        rows_iter = ws.iter_rows(values_only=True)
        header_row = next(rows_iter, None)
        if not header_row:
            return []
        headers = [clean_val(h) for h in header_row]

        faqs: list[dict] = []
        for raw_row in rows_iter:
            row = {
                headers[i]: clean_val(raw_row[i]) if i < len(raw_row) else ""
                for i in range(len(headers))
                if headers[i]
            }
            q = row.get("Câu hỏi khách hàng", "")
            a = row.get("Câu trả lời", "")
            topic = row.get("Chủ đề", "")
            trap = row.get("Đánh dấu câu bẫy", "")
            trap_type = row.get("Loại câu bẫy", "")
            note = row.get("Ghi chú xử lý", "")

            if not q or not a:
                continue

            lines = [
                f"Chủ đề: {topic}",
                f"Câu hỏi khách hàng thường gặp: {q}",
                f"Câu trả lời chuẩn: {a}",
            ]
            if trap and trap.lower() not in ("không", "nan"):
                lines.append(f"Lưu ý câu hỏi bẫy ({trap_type}): {note}")

            faqs.append(
                {
                    "title": f"FAQ ({topic}): {q[:70]}",
                    "content": "\n".join(lines),
                    "item_type": "faq",
                    "category": "faq",
                    "tags": ["faq", topic.lower()],
                    "source": faq_file.name,
                    "is_active": True,
                }
            )
        return faqs
    finally:
        wb.close()


def get_existing_titles(api_url: str, headers: dict[str, str], timeout: int) -> set[str]:
    titles: set[str] = set()
    offset = 0
    while True:
        resp = requests.get(
            f"{api_url}?limit=200&offset={offset}",
            headers=headers,
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        items = data.get("items", [])
        if not items:
            break
        for it in items:
            t = it.get("title", "")
            if t:
                titles.add(t)
        offset += len(items)
    return titles


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Import dữ liệu doanh nghiệp, sản phẩm và FAQ vào Knowledge API.")
    parser.add_argument("--faq-file", default=DEFAULT_FAQ_FILE, help="Đường dẫn file Excel FAQ.")
    parser.add_argument("--faq-sheet", default=DEFAULT_FAQ_SHEET, help="Tên sheet FAQ.")
    parser.add_argument("--api-url", default=None, help="API URL (mặc định đọc env API_URL).")
    parser.add_argument("--api-key", default=None, help="API key (mặc định đọc env APP_API_KEY).")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="HTTP timeout (giây).")
    parser.add_argument("--resume", action="store_true", help="Chỉ nạp các mục chưa tồn tại trên server.")
    parser.add_argument("--dry-run", action="store_true", help="Chỉ xem trước, không gửi dữ liệu lên API.")
    return parser.parse_args()


def main() -> int:
    load_dotenv_file()
    args = parse_args()

    api_url = (args.api_url or os.getenv("API_URL") or DEFAULT_API_URL).rstrip("/")
    api_key = args.api_key or os.getenv("APP_API_KEY", "")

    all_items: list[dict] = []
    all_items.extend(build_company_and_policies())
    all_items.extend(build_products())
    all_items.extend(build_faqs(Path(args.faq_file), args.faq_sheet))

    print(f"Tổng số bản ghi chuẩn bị nạp: {len(all_items)}")
    by_cat: dict[str, int] = {}
    for it in all_items:
        cat = str(it.get("category", "other"))
        by_cat[cat] = by_cat.get(cat, 0) + 1
    for cat, cnt in by_cat.items():
        print(f"  - Category '{cat}': {cnt} mục")

    if args.resume:
        headers = build_headers(api_key)
        existing = get_existing_titles(api_url, headers, args.timeout)
        before = len(all_items)
        all_items = [it for it in all_items if it["title"] not in existing]
        print(f"Đã có trên server: {before - len(all_items)} | Cần nạp bù: {len(all_items)}")

    if args.dry_run:
        sample = next((x for x in all_items if x.get("category") == "product"), all_items[0] if all_items else None)
        if sample:
            print("\n--- XEM TRƯỚC MẪU ĐẦU TIÊN ---")
            print(sample["title"])
            print(sample["content"])
        print("\n[CHẾ ĐỘ DRY_RUN]: Chưa gửi dữ liệu lên API.")
        return 0

    if not all_items:
        print("Không có mục mới nào cần nạp.")
        return 0

    headers = build_headers(api_key)
    success = 0
    failed = 0
    timed_out = 0

    for idx, payload in enumerate(all_items, start=1):
        try:
            resp = requests.post(api_url, headers=headers, json=payload, timeout=args.timeout)
            resp.raise_for_status()
            success += 1
        except requests.exceptions.ReadTimeout:
            timed_out += 1
            print(
                f"[ReadTimeout >{args.timeout}s ở mục {idx}] {payload['title']} "
                "(chưa xác nhận thành công; chạy lại với --resume để kiểm tra)"
            )
        except requests.exceptions.RequestException as exc:
            failed += 1
            detail = ""
            if getattr(exc, "response", None) is not None:
                detail = f" -> {exc.response.status_code}: {exc.response.text}"
            print(f"[Lỗi {idx}] {payload['title']}{detail or f' -> {exc}'}")

        if idx % 15 == 0 or idx == len(all_items):
            print(
                f"Tiến độ: {idx}/{len(all_items)} "
                f"(Thành công: {success}, Timeout: {timed_out}, Lỗi: {failed})"
            )

    return 0 if (failed == 0 and timed_out == 0) else 1


if __name__ == "__main__":
    sys.exit(main())
