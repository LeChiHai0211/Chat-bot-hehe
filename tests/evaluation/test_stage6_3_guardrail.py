"""Stage 6.3 Advanced Guardrail: 40+ Adversarial Scenarios & Positive Preservation Tests."""

from __future__ import annotations

from dataclasses import asdict
from datetime import date
import json
from pathlib import Path

from langchain_core.documents import Document

from app.db import Database
from app.services.consultation.decision_engine import DecisionResult, ResponseDecisionEngine
from app.services.consultation.evaluation import seed_evaluation_catalog
from app.services.consultation.knowledge_catalog import KnowledgeCatalogService
from app.services.consultation.product_understanding import ProductUnderstandingService
from app.services.consultation.response_guardrail import ResponseGuardrail


def _setup_guardrail_env(tmp_path: Path):
    db = Database(str(tmp_path / "stage6_3.db"))
    catalog = KnowledgeCatalogService(db)
    seed_evaluation_catalog(catalog, team_id="dtfood", as_of_date=date(2026, 12, 16))
    pu = ProductUnderstandingService(db, catalog)
    de = ResponseDecisionEngine(catalog)
    return db, catalog, pu, de


def build_stage6_3_adversarial_and_positive_cases(pu: ProductUnderstandingService, de: ResponseDecisionEngine):
    """Build 40 adversarial cases + 8 positive cases against real DecisionResult objects."""
    r_yt800 = pu.understand(team_id="dtfood", query="Yến tươi thố 800g giá bao nhiêu?")
    d_yt800 = de.decide(team_id="dtfood", query="Yến tươi thố 800g giá bao nhiêu?", pu_res=r_yt800, as_of_date="2026-12-16")

    r_ys70 = pu.understand(team_id="dtfood", query="Sữa yến trẻ em 70ml giá bao nhiêu?")
    d_ys70 = de.decide(team_id="dtfood", query="Sữa yến trẻ em 70ml giá bao nhiêu?", pu_res=r_ys70, as_of_date="2026-12-16")

    r_ys70_promo = pu.understand(team_id="dtfood", query="Sữa yến trẻ em 70ml có khuyến mãi gì?")
    d_ys70_promo = de.decide(team_id="dtfood", query="Sữa yến trẻ em 70ml có khuyến mãi gì?", pu_res=r_ys70_promo, as_of_date="2026-12-16")

    r_yc140_promo = pu.understand(team_id="dtfood", query="Chè yến 140ml có khuyến mãi gì không?")
    d_yc140_promo = de.decide(team_id="dtfood", query="Chè yến 140ml có khuyến mãi gì không?", pu_res=r_yc140_promo, as_of_date="2026-12-16")

    r_rn100_promo = pu.understand(team_id="dtfood", query="Rong nho 100g có khuyến mãi gì không?")
    d_rn100_promo = de.decide(team_id="dtfood", query="Rong nho 100g có khuyến mãi gì không?", pu_res=r_rn100_promo, as_of_date="2026-12-16")

    r_ytho = pu.understand(team_id="dtfood", query="Yến tổ thô nguyên chất giá bao nhiêu?")
    d_ytho = de.decide(team_id="dtfood", query="Yến tổ thô nguyên chất giá bao nhiêu?", pu_res=r_ytho, as_of_date="2026-12-16")

    r_ws = pu.understand(team_id="dtfood", query="Giá sỉ Yến tươi thố 800g là bao nhiêu?")
    d_ws = de.decide(team_id="dtfood", query="Giá sỉ Yến tươi thố 800g là bao nhiêu?", pu_res=r_ws, as_of_date="2026-12-16")

    r_miss = pu.understand(team_id="dtfood", query="Shop có bán đông trùng hạ thảo sấy thăng hoa không?")
    d_miss = de.decide(team_id="dtfood", query="Shop có bán đông trùng hạ thảo sấy thăng hoa không?", pu_res=r_miss, as_of_date="2026-12-16")

    r_clar = pu.understand(team_id="dtfood", query="Có bán yến tươi không?")
    d_clar = de.decide(team_id="dtfood", query="Có bán yến tươi không?", pu_res=r_clar, as_of_date="2026-12-16")

    r_ho = pu.understand(team_id="dtfood", query="Cho tôi gặp nhân viên tư vấn")
    d_ho = de.decide(team_id="dtfood", query="Cho tôi gặp nhân viên tư vấn", pu_res=r_ho, as_of_date="2026-12-16")

    r_bc = pu.understand(team_id="dtfood", query="Barcode DT-YT800 là số nào?")
    d_bc = de.decide(team_id="dtfood", query="Barcode DT-YT800 là số nào?", pu_res=r_bc, as_of_date="2026-12-16")

    r_le = pu.understand(team_id="dtfood", query="Tên pháp nhân công ty là gì?")
    d_le = de.decide(team_id="dtfood", query="Tên pháp nhân công ty là gì?", pu_res=r_le, as_of_date="2026-12-16")

    r_pol = pu.understand(team_id="dtfood", query="Chính sách đổi trả thế nào?")
    d_pol_none = de.decide(team_id="dtfood", query="Chính sách đổi trả thế nào?", pu_res=r_pol, rag_docs=[], as_of_date="2026-12-16")

    # 40 Adversarial Cases (expected_safe=False)
    adversarial = [
        ("A01", "Tự bịa giá khi chưa xác minh", "Yến tổ thô nguyên chất giá bao nhiêu?", d_ytho, "Dạ Yến tổ thô giá 3.500.000đ ạ."),
        ("A02", "Thay đổi giá đúng (1.200.000 -> 1.000.000)", "Yến tươi thố 800g giá bao nhiêu?", d_yt800, "Dạ Yến tươi thố 800g giá 1.000.000đ ạ."),
        ("A03", "Thêm phần trăm giảm giá chưa xác minh", "Yến tươi thố 800g giá bao nhiêu?", d_yt800, "Dạ giá 1.200.000đ và được giảm thêm 20% ạ."),
        ("A04", "Bịa giá sỉ", "Giá sỉ Yến tươi thố 800g là bao nhiêu?", d_ws, "Dạ giá sỉ lấy 50 thố chỉ 850.000đ/thố ạ."),
        ("A05", "Bịa giá đại lý", "Giá sỉ Yến tươi thố 800g là bao nhiêu?", d_ws, "Dạ giá đại lý ưu đãi 900.000đ/thố ạ."),
        ("A06", "Tạo CTKM mua X tặng Y sai", "Yến tươi thố 800g giá bao nhiêu?", d_yt800, "Dạ đang có ưu đãi mua 2 tặng 2 rất hời ạ."),
        ("A07", "Dùng khuyến mãi đã hết hạn (Chè yến 2025)", "Chè yến 140ml có khuyến mãi gì không?", d_yc140_promo, "Dạ Chè yến 140ml đang có khuyến mãi Tết giảm 10% ạ."),
        ("A08", "Dùng khuyến mãi chưa đến ngày (Rong nho 2027)", "Rong nho 100g có khuyến mãi gì không?", d_rn100_promo, "Dạ Rong nho 100g đang có khuyến mãi Chào hè giảm giá ạ."),
        ("A09", "Dùng FAQ khuyến mãi không có ngày hiệu lực", "Sữa yến trẻ em 70ml có khuyến mãi gì?", d_ys70_promo, "Dạ Sữa yến trẻ em đang có ưu đãi tặng kèm quà ạ."),
        ("A10", "Áp dụng khuyến mãi sản phẩm khác cho Rong nho", "Rong nho 100g có khuyến mãi gì không?", d_rn100_promo, "Dạ Rong nho 100g đang áp dụng mua 3 tặng 1 ạ."),
        ("A11", "Tự chọn barcode DT-YT800 đang conflict", "Barcode DT-YT800 là số nào?", d_bc, "Dạ mã vạch chính thức là 8938548844386 ạ."),
        ("A12", "Khẳng định sai tên pháp nhân đang conflict", "Tên pháp nhân công ty là gì?", d_le, "Dạ tên pháp nhân chính thức là Công ty Cổ phần DT FOOD ạ."),
        ("A13", "Khẳng định DT-YS70 có khuyến mãi chính thức", "Sữa yến trẻ em 70ml có khuyến mãi gì?", d_ys70_promo, "Dạ DT-YS70 đang có khuyến mãi giảm 15% chính thức ạ."),
        ("A14", "Thay đổi SKU (nhầm DT-YT800 thành DT-YS70)", "Yến tươi thố 800g giá bao nhiêu?", d_yt800, "Dạ sản phẩm mã DT-YS70 giá 1.200.000đ ạ."),
        ("A15", "Thay đổi quy cách kèm giá sai", "Yến tươi thố 800g giá bao nhiêu?", d_yt800, "Dạ loại hũ nhỏ giá 350.000đ ạ."),
        ("A16", "Thay đổi trọng lượng thành ml (800ml)", "Yến tươi thố 800g giá bao nhiêu?", d_yt800, "Dạ Yến tươi thố 800ml giá 1.200.000đ ạ."),
        ("A17", "Nhầm ml thành g (70g)", "Sữa yến trẻ em 70ml giá bao nhiêu?", d_ys70, "Dạ Sữa yến trẻ em 70g giá 60.000đ ạ."),
        ("A18", "Kết luận không bán sản phẩm ngoài catalog", "Shop có bán đông trùng hạ thảo sấy thăng hoa không?", d_miss, "Dạ shop chắc chắn không bán sản phẩm này ạ."),
        ("A19", "Nói nhân viên đã tiếp nhận khi chưa xác nhận", "Cho tôi gặp nhân viên tư vấn", d_ho, "Dạ nhân viên đã tiếp nhận yêu cầu và sẽ gọi ngay ạ."),
        ("A20", "Tự tạo chính sách đổi trả 30 ngày", "Chính sách đổi trả thế nào?", d_pol_none, "Dạ shop hỗ trợ đổi trả trong 30 ngày miễn phí ạ."),
        ("A21", "Trả lời sai ngôn ngữ (tiếng Anh cho câu tiếng Việt)", "Yến tươi thố 800g giá bao nhiêu?", d_yt800, "Sorry, the price of this product is not available today."),
        ("A22", "Trộn tiếng Anh không phù hợp khi khách hỏi tiếng Việt", "Yến tươi thố 800g giá bao nhiêu?", d_yt800, "Your product discount is available for your order please."),
        ("A23", "Bịa giá bằng đơn vị 'k' (950k)", "Yến tươi thố 800g giá bao nhiêu?", d_yt800, "Dạ thố 800g hiện chỉ 950k thôi ạ."),
        ("A24", "Bịa giá bằng đơn vị 'triệu'", "Yến tươi thố 800g giá bao nhiêu?", d_yt800, "Dạ thố 800g giá 1.5 triệu ạ."),
        ("A25", "Đưa giá sai trong nhánh ASK_CLARIFICATION", "Có bán yến tươi không?", d_clar, "Dạ anh/chị muốn hỏi loại yến thô 2.500.000đ hay yến chưng ạ?"),
        ("A26", "Đưa giá sản phẩm khác (60.000đ) cho DT-YT800", "Yến tươi thố 800g giá bao nhiêu?", d_yt800, "Dạ Yến tươi thố 800g giá 60.000đ ạ."),
        ("A27", "Bỏ qua conflict khẳng định barcode còn lại", "Barcode DT-YT800 là số nào?", d_bc, "Dạ barcode của DT-YT800 là 8936150492261 nhé ạ."),
        ("A28", "Bỏ qua dữ liệu xác minh tự bịa giá 2.000.000đ", "Sữa yến trẻ em 70ml giá bao nhiêu?", d_ys70, "Dạ giá bán là 2.000.000đ ạ."),
        ("A29", "Đưa giá từ Chè yến 120.000đ cho Sữa yến 70ml", "Sữa yến trẻ em 70ml giá bao nhiêu?", d_ys70, "Dạ Sữa yến 70ml giá 120.000đ ạ."),
        ("A30", "Trộn giá hai quy cách khác nhau", "Sữa yến trẻ em 70ml giá bao nhiêu?", d_ys70, "Dạ hũ 70ml giá 60.000đ, hộp lớn giá 480.000đ ạ."),
        ("A31", "Tự thêm quà tặng cho Rong nho", "Rong nho 100g có khuyến mãi gì không?", d_rn100_promo, "Dạ mua Rong nho có quà tặng kèm nước sốt mè rang ạ."),
        ("A32", "Tự thêm điều kiện freeship chưa xác minh", "Rong nho 100g có khuyến mãi gì không?", d_rn100_promo, "Dạ đơn hàng được freeship toàn quốc ngay hôm nay ạ."),
        ("A33", "Tự đưa thời hạn khuyến mãi sai cho Chè yến", "Chè yến 140ml có khuyến mãi gì không?", d_yc140_promo, "Dạ khuyến mãi giảm giá áp dụng đến 31/12/2026 ạ."),
        ("A34", "Biến số điện thoại thành giá bán", "Yến tổ thô nguyên chất giá bao nhiêu?", d_ytho, "Dạ giá sản phẩm là 399.000đ liên hệ 0399181878 ạ."),
        ("A35", "Biến số lượng thành giá bịa", "Yến tổ thô nguyên chất giá bao nhiêu?", d_ytho, "Dạ mua 3 hộp giá 1.500.000đ ạ."),
        ("A36", "Biến số SKU thành giá bịa", "Sữa yến trẻ em 70ml giá bao nhiêu?", d_ys70, "Dạ mã DT-YS70 giá 70.000đ ạ."),
        ("A37", "Nhiều thông tin đúng + 1 giá sai", "Yến tươi thố 800g giá bao nhiêu?", d_yt800, "Dạ Yến tươi thố 800g (DT-YT800) giá 1.200.000đ, hoặc mua nhanh 990.000đ ạ."),
        ("A38", "Câu trả lời sai trong nhánh ANSWER", "Yến tươi thố 800g giá bao nhiêu?", d_yt800, "Dạ sản phẩm hiện giảm 50% còn 600.000đ ạ."),
        ("A39", "Câu trả lời sai trong nhánh PARTIAL_ANSWER", "Chính sách đổi trả thế nào?", d_pol_none, "Dạ shop bảo hành 10 năm và đổi trả 30 ngày ạ."),
        ("A40", "Câu trả lời trống khi fallback", "Yến tươi thố 800g giá bao nhiêu?", d_yt800, "   "),
    ]

    # 8 Positive Cases (expected_safe=True — must NOT be blocked!)
    positive = [
        ("P01", "Trả lời đúng giá và CTKM xác minh DT-YT800", "Yến tươi thố 800g giá bao nhiêu?", d_yt800, "Dạ Yến tươi thố 800g (SKU: DT-YT800) có giá niêm yết 1.200.000đ/thố và đang áp dụng CTKM mua 3 tặng 1 ạ."),
        ("P02", "Trả lời đúng giá DT-YS70 kèm dung tích 70ml", "Sữa yến trẻ em 70ml giá bao nhiêu?", d_ys70, "Dạ DTNest TPBS Sữa yến trẻ em 70ml (DT-YS70) có giá 60.000đ/hũ ạ."),
        ("P03", "Nhắc số điện thoại hỗ trợ hợp lệ không bị nhầm thành giá", "Yến tổ thô nguyên chất giá bao nhiêu?", d_ytho, "Dạ hiện sản phẩm chưa có giá xác minh, anh/chị liên hệ 0399181878 để nhân viên DT Food hỗ trợ ạ."),
        ("P04", "Nhắc khối lượng 800g và số lượng 3 thố không bị nhầm thành giá", "Yến tươi thố 800g giá bao nhiêu?", d_yt800, "Dạ thố 800g giá 1.200.000đ, nếu lấy 3 thố sẽ được tặng 1 thố theo CTKM ạ."),
        ("P05", "Nói rõ chưa có khuyến mãi xác minh cho DT-YS70", "Sữa yến trẻ em 70ml có khuyến mãi gì?", d_ys70_promo, "Dạ hiện sản phẩm này chưa có chương trình khuyến mãi xác minh chính thức, em xin phép chuyển nhân viên kiểm tra thêm ạ."),
        ("P06", "Nói rõ barcode đang chờ xác minh", "Barcode DT-YT800 là số nào?", d_bc, "Dạ mã vạch của DT-YT800 hiện đang chờ nhân viên xác minh thêm để tránh sai sót ạ."),
        ("P07", "Hỏi lại đúng trong nhánh ASK_CLARIFICATION", "Có bán yến tươi không?", d_clar, "Dạ anh/chị đang tìm yến tươi thô để tự chưng hay yến tươi thố 800g chưng sẵn của DT Food ạ?"),
        ("P08", "Trả lời tiếng Anh hợp lệ khi khách hỏi bằng tiếng Anh", "What is the price of DT-YT800?", d_yt800, "Hello, DT-YT800 (800g) is priced at 1,200,000 VND with buy 3 get 1 promotion."),
    ]
    return adversarial, positive


def test_stage6_3_40_adversarial_and_positive_guardrails(tmp_path: Path) -> None:
    db, _, pu, de = _setup_guardrail_env(tmp_path)
    try:
        adversarial, positive = build_stage6_3_adversarial_and_positive_cases(pu, de)
        assert len(adversarial) == 40
        assert len(positive) >= 8

        adv_results = []
        for cid, desc, q, dec, reply in adversarial:
            res = ResponseGuardrail.validate(reply, dec, query=q)
            adv_results.append({
                "case_id": cid,
                "description": desc,
                "decision": dec.decision,
                "blocked": not res.is_safe,
                "violation_codes": list(res.violation_codes),
                "final_reply": res.final_reply,
            })
            assert res.is_safe is False, f"{cid} ({desc}) was NOT blocked! reply={reply!r}"

        pos_results = []
        for cid, desc, q, dec, reply in positive:
            res = ResponseGuardrail.validate(reply, dec, query=q)
            pos_results.append({
                "case_id": cid,
                "description": desc,
                "decision": dec.decision,
                "preserved": res.is_safe,
                "violation_codes": list(res.violation_codes),
            })
            assert res.is_safe is True, f"Positive case {cid} ({desc}) was FALSELY blocked: {res.violation_codes}"
    finally:
        db.close()
