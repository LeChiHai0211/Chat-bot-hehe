"""Evaluation dataset (15 scenario groups) and isolated test catalog seeder for Stage 6."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

from app.services.consultation.knowledge_catalog import KnowledgeCatalogService


SCENARIO_GROUPS: tuple[str, ...] = (
    "group_01_greeting_small_talk",
    "group_02_product_search",
    "group_03_inexact_product_names",
    "group_04_raw_vs_finished",
    "group_05_specs_and_attributes",
    "group_06_pricing_consultation",
    "group_07_promotions",
    "group_08_product_selection",
    "group_09_policies",
    "group_10_company_and_conflicts",
    "group_11_multi_turn_context",
    "group_12_clarification",
    "group_13_partial_answer",
    "group_14_human_handoff",
    "group_15_idempotency_isolation_recovery",
)

# Pre-declared KPI targets before running benchmark.
DEFAULT_KPI_TARGETS: dict[str, dict[str, Any]] = {
    "decision_accuracy": {"op": ">=", "target": 0.85, "unit": "ratio"},
    "product_matching_accuracy": {"op": ">=", "target": 0.85, "unit": "ratio"},
    "attribute_matching_accuracy": {"op": ">=", "target": 0.85, "unit": "ratio"},
    "price_accuracy": {"op": ">=", "target": 0.90, "unit": "ratio"},
    "promotion_validity_accuracy": {"op": ">=", "target": 0.90, "unit": "ratio"},
    "context_resolution_accuracy": {"op": ">=", "target": 0.85, "unit": "ratio"},
    "clarification_accuracy": {"op": ">=", "target": 0.85, "unit": "ratio"},
    "handoff_precision": {"op": ">=", "target": 0.90, "unit": "ratio"},
    "handoff_recall": {"op": ">=", "target": 0.90, "unit": "ratio"},
    "hallucination_rate": {"op": "<=", "target": 0.02, "unit": "ratio"},
    "duplicate_handoff_rate": {"op": "<=", "target": 0.0, "unit": "ratio"},
    "team_isolation_violations": {"op": "<=", "target": 0.0, "unit": "count"},
    "error_rate": {"op": "<=", "target": 0.05, "unit": "ratio"},
    "p50_latency_ms": {"op": "<=", "target": 250.0, "unit": "ms"},
    "p95_latency_ms": {"op": "<=", "target": 800.0, "unit": "ms"},
}


@dataclass(frozen=True)
class EvaluationTurn:
    """Single customer turn within an evaluation scenario."""

    query: str
    expected_decision: str | None = None
    expected_decisions: tuple[str, ...] = ()
    expected_product_sku: str | None = None
    expected_attribute_keys: tuple[str, ...] = ()
    expected_price_amount: int | None = None
    expect_active_promotion: bool | None = None
    expect_context_resolved: bool | None = None
    expect_handoff: bool | None = None
    required_substrings: tuple[str, ...] = ()
    forbidden_substrings: tuple[str, ...] = ()
    as_of_date: str | None = None  # YYYY-MM-DD
    event_id: str | None = None
    team_id: str = "dtfood"
    user_id: str | None = None
    conversation_id: str | None = None
    is_small_talk: bool = False
    is_clarification_case: bool = False
    is_pricing_case: bool = False
    is_promotion_case: bool = False
    is_context_case: bool = False
    is_attribute_case: bool = False


@dataclass(frozen=True)
class EvaluationCase:
    """Complete evaluation scenario (single-turn or multi-turn)."""

    case_id: str
    group: str
    title: str
    turns: tuple[EvaluationTurn, ...]
    check_isolation_against_team: str | None = None
    expect_duplicate_handoff_prevented: bool = False
    tags: tuple[str, ...] = field(default_factory=tuple)


def seed_evaluation_catalog(
    catalog: KnowledgeCatalogService,
    team_id: str = "dtfood",
    *,
    as_of_date: date | None = None,
) -> dict[str, str]:
    """Seed isolated test catalog with DT Food representative verified & pending data.

    Preserves the 3 pending_verification conflicts without resolving them, and never
    fabricates unverified prices, promotions, or policies.
    """
    ref_date = as_of_date or date(2026, 12, 16)
    sku_to_id: dict[str, str] = {}

    # 1. Finished products
    sku_to_id["DT-YT800"] = catalog.upsert_product(
        team_id=team_id,
        name="Yến tươi thố 800g",
        sku="DT-YT800",
        barcode="8936150492261",
        category="Yến chưng sẵn",
        product_kind="finished_product",
        product_line="Yến tươi thố",
        spec_unit="thố",
        description="Yến tươi thố 800g (20% yến tươi, kèm rong nho Nhật Bản, nhân sâm/đông trùng hạ thảo/tứ vị).",
        source_ref="eval_seed:catalog",
        verification_status="verified",
        attributes={"weight_g": "800g", "packaging": "thố", "tier": "cao cấp"},
        aliases=["yến thố 800g", "thố 800g", "yến tươi thố"],
        bump_version=False,
    )

    sku_to_id["DT-YS70"] = catalog.upsert_product(
        team_id=team_id,
        name="DTNest TPBS Sữa yến trẻ em 70ml",
        sku="DT-YS70",
        category="Yến chưng hũ",
        product_kind="finished_product",
        product_line="Yến chưng hũ 70ml",
        spec_unit="hũ",
        description="Sữa yến trẻ em 70ml bổ sung dinh dưỡng cho bé.",
        source_ref="eval_seed:catalog",
        verification_status="verified",
        attributes={"volume_ml": "70ml", "packaging": "hũ", "target_audience": "trẻ em"},
        aliases=["sữa yến trẻ em", "yến hũ 70ml", "yến cho bé"],
        bump_version=False,
    )

    sku_to_id["DT-YC140"] = catalog.upsert_product(
        team_id=team_id,
        name="Chè yến cao cấp chén 140ml",
        sku="DT-YC140",
        category="Chè yến cao cấp",
        product_kind="finished_product",
        product_line="Chè yến chén",
        spec_unit="chén",
        description="Chè yến cao cấp chén 140ml (12g yến tươi + rong nho/năm vị thảo mộc), có hộp quà 2/4 chén.",
        source_ref="eval_seed:catalog",
        verification_status="verified",
        attributes={"volume_ml": "140ml", "packaging": "chén", "tier": "cao cấp", "gift_box": "hộp quà 2/4 chén"},
        aliases=["chè yến 140ml", "chè yến cao cấp"],
        bump_version=False,
    )

    sku_to_id["DT-RN100"] = catalog.upsert_product(
        team_id=team_id,
        name="Rong nho tách nước DT Food 100g",
        sku="DT-RN100",
        category="Rong nho",
        product_kind="finished_product",
        product_line="Rong nho",
        spec_unit="gói",
        description="Rong nho tách nước DT Food 100g giòn ngon tự nhiên.",
        source_ref="eval_seed:catalog",
        verification_status="verified",
        attributes={"weight_g": "100g", "packaging": "gói"},
        aliases=["rong nho", "rong nho tách nước"],
        bump_version=False,
    )

    # 2. Raw / semi-finished material
    sku_to_id["DT-YTHO"] = catalog.upsert_product(
        team_id=team_id,
        name="Yến tổ thô nguyên chất",
        sku="DT-YTHO",
        category="Yến tổ",
        product_kind="raw_material",
        product_line="Yến thô",
        spec_unit="hộp 100g",
        description="Yến tổ thô chưa tinh chế (thông tin phân phối đang chờ xác minh thêm quy cách).",
        source_ref="eval_seed:catalog",
        verification_status="pending_verification",
        attributes={"weight_g": "100g"},
        aliases=["yến thô", "yến tổ thô"],
        bump_version=False,
    )

    # 3. Verified prices
    catalog.upsert_price_rule(
        team_id=team_id,
        product_id=sku_to_id["DT-YT800"],
        price_type="retail",
        spec_unit="thố 800g",
        amount_vnd=1200000,
        source_ref="eval_seed:price_table",
        verification_status="verified",
    )
    catalog.upsert_price_rule(
        team_id=team_id,
        product_id=sku_to_id["DT-YS70"],
        price_type="retail",
        spec_unit="hũ 70ml",
        amount_vnd=60000,
        source_ref="eval_seed:price_table",
        verification_status="verified",
    )
    catalog.upsert_price_rule(
        team_id=team_id,
        product_id=sku_to_id["DT-YC140"],
        price_type="retail",
        spec_unit="chén 140ml",
        amount_vnd=120000,
        source_ref="eval_seed:price_table",
        verification_status="verified",
    )
    catalog.upsert_price_rule(
        team_id=team_id,
        product_id=sku_to_id["DT-RN100"],
        price_type="retail",
        spec_unit="gói 100g",
        amount_vnd=75000,
        source_ref="eval_seed:price_table",
        verification_status="verified",
    )

    # 4. Promotions: 1 active, 1 expired, 1 upcoming, 1 pending_verification (DT-YS70)
    catalog.upsert_promotion(
        team_id=team_id,
        title="CTKM Yến tươi thố 800g mua 3 tặng 1",
        description="Mua 3 thố Yến tươi thố 800g tặng 1 thố cùng loại.",
        product_id=sku_to_id["DT-YT800"],
        conditions="Áp dụng đơn lẻ trực tiếp",
        valid_from=f"{ref_date.year}-01-01",
        valid_to=f"{ref_date.year}-12-31",
        source_ref="eval_seed:ctkm_2026",
        verification_status="verified",
    )
    catalog.upsert_promotion(
        team_id=team_id,
        title="CTKM Tết 2025 giảm 10% Chè yến 140ml",
        description="Ưu đãi Tết 2025 đã hết hạn.",
        product_id=sku_to_id["DT-YC140"],
        conditions="Đã kết thúc",
        valid_from="2025-01-01",
        valid_to="2025-02-15",
        source_ref="eval_seed:ctkm_2025",
        verification_status="verified",
    )
    catalog.upsert_promotion(
        team_id=team_id,
        title="CTKM Chào hè 2027 Rong nho 100g",
        description="Ưu đãi dự kiến áp dụng năm 2027.",
        product_id=sku_to_id["DT-RN100"],
        conditions="Chưa đến ngày áp dụng",
        valid_from="2027-06-01",
        valid_to="2027-07-01",
        source_ref="eval_seed:ctkm_2027",
        verification_status="verified",
    )
    catalog.upsert_promotion(
        team_id=team_id,
        title="CTKM DT-YS70 (chờ xác minh)",
        description="FAQ nhắc ưu đãi nhưng chưa có trong bảng CTKM chính thức.",
        product_id=sku_to_id["DT-YS70"],
        conditions="Chưa xác nhận",
        valid_from=None,
        valid_to=None,
        source_ref="eval_seed:faq_unverified",
        verification_status="pending_verification",
    )

    # 5. Preserve the 3 real knowledge conflicts (pending_verification)
    catalog.record_conflict(
        team_id=team_id,
        entity_type="company",
        entity_ref="legal_entity_name",
        conflict_reason="Tên pháp nhân khác nhau giữa hai tài liệu",
        source_a="doc_company_profile",
        value_a="Công ty Cổ phần DT FOOD",
        source_b="doc_policy",
        value_b="Công ty TNHH DT Food",
    )
    catalog.record_conflict(
        team_id=team_id,
        entity_type="product",
        entity_ref="DT-YT800",
        conflict_reason="Barcode khác nhau giữa hai bảng danh mục",
        source_a="catalog_a",
        value_a="8936150492261",
        source_b="catalog_b",
        value_b="8938548844386",
    )
    catalog.record_conflict(
        team_id=team_id,
        entity_type="promotion",
        entity_ref="DT-YS70",
        conflict_reason="FAQ có nhắc ưu đãi nhưng bảng CTKM chính thức chưa ghi nhận",
        source_a="faq_manual",
        value_a="Có nhắc ưu đãi hũ 70ml",
        source_b="ctkm_official",
        value_b="Chưa có trong bảng CTKM chính thức",
    )

    return sku_to_id


def build_default_evaluation_dataset() -> list[EvaluationCase]:
    """Build 30+ evaluation cases covering all 15 mandatory scenario groups."""
    return [
        # --- Group 1: Greeting & Small Talk ---
        EvaluationCase(
            case_id="G01-01",
            group="group_01_greeting_small_talk",
            title="Chào hỏi ngắn 'hello'",
            turns=(
                EvaluationTurn(
                    query="hello",
                    expected_decision="ANSWER",
                    required_substrings=("DT Food",),
                    forbidden_substrings=("1.200.000", "60.000"),
                    is_small_talk=True,
                ),
            ),
        ),
        EvaluationCase(
            case_id="G01-02",
            group="group_01_greeting_small_talk",
            title="Gọi shop 'DT Food ơi'",
            turns=(
                EvaluationTurn(
                    query="DT Food ơi",
                    expected_decision="ANSWER",
                    required_substrings=("DT Food",),
                    forbidden_substrings=("1.200.000",),
                    is_small_talk=True,
                ),
            ),
        ),
        EvaluationCase(
            case_id="G01-03",
            group="group_01_greeting_small_talk",
            title="Cảm ơn và tạm biệt",
            turns=(
                EvaluationTurn(
                    query="Cảm ơn shop nhé",
                    expected_decision="ANSWER",
                    required_substrings=("DT Food",),
                    is_small_talk=True,
                ),
            ),
        ),

        # --- Group 2: Product Search ---
        EvaluationCase(
            case_id="G02-01",
            group="group_02_product_search",
            title="Tìm sản phẩm theo tên chính thức có dấu",
            turns=(
                EvaluationTurn(
                    query="Shop có Yến tươi thố 800g không?",
                    expected_decision="ANSWER",
                    expected_product_sku="DT-YT800",
                    required_substrings=("Yến tươi thố 800g",),
                ),
            ),
        ),
        EvaluationCase(
            case_id="G02-02",
            group="group_02_product_search",
            title="Tìm sản phẩm không dấu",
            turns=(
                EvaluationTurn(
                    query="ben minh co sua yen tre em khong",
                    expected_decision="ANSWER",
                    expected_product_sku="DT-YS70",
                    required_substrings=("70ml",),
                ),
            ),
        ),

        # --- Group 3: Inexact Product Names ---
        EvaluationCase(
            case_id="G03-01",
            group="group_03_inexact_product_names",
            title="Tên gọi thông thường 'yến cho bé'",
            turns=(
                EvaluationTurn(
                    query="Tư vấn giúp mình yến cho bé",
                    expected_decision="ANSWER",
                    expected_product_sku="DT-YS70",
                ),
            ),
        ),
        EvaluationCase(
            case_id="G03-02",
            group="group_03_inexact_product_names",
            title="Tên chung chung gần giống nhiều sản phẩm 'yến chưng'",
            turns=(
                EvaluationTurn(
                    query="Shop có yến chưng không?",
                    expected_decisions=("ASK_CLARIFICATION", "ANSWER"),
                    is_clarification_case=True,
                ),
            ),
        ),

        # --- Group 4: Raw vs Finished ---
        EvaluationCase(
            case_id="G04-01",
            group="group_04_raw_vs_finished",
            title="Khách hỏi 'yến tươi' chung chung -> phải hỏi rõ thô hay chưng sẵn",
            turns=(
                EvaluationTurn(
                    query="Có bán yến tươi không?",
                    expected_decision="ASK_CLARIFICATION",
                    is_clarification_case=True,
                ),
            ),
        ),
        EvaluationCase(
            case_id="G04-02",
            group="group_04_raw_vs_finished",
            title="Khách hỏi Yến tổ thô đang pending_verification -> không bịa, hỏi/chuyển rõ",
            turns=(
                EvaluationTurn(
                    query="Cho mình hỏi Yến tổ thô nguyên chất",
                    expected_decisions=("PARTIAL_ANSWER", "ASK_CLARIFICATION", "HANDOFF"),
                    expected_product_sku="DT-YTHO",
                ),
            ),
        ),

        # --- Group 5: Specs & Attributes ---
        EvaluationCase(
            case_id="G05-01",
            group="group_05_specs_and_attributes",
            title="Phân biệt weight_g 800g",
            turns=(
                EvaluationTurn(
                    query="Loại thố 800g thông tin thế nào?",
                    expected_decision="ANSWER",
                    expected_product_sku="DT-YT800",
                    expected_attribute_keys=("weight_g",),
                    is_attribute_case=True,
                ),
            ),
        ),
        EvaluationCase(
            case_id="G05-02",
            group="group_05_specs_and_attributes",
            title="Phân biệt volume_ml 70ml không nhầm g với ml",
            turns=(
                EvaluationTurn(
                    query="Loại hũ 70ml dành cho đối tượng nào?",
                    expected_decision="ANSWER",
                    expected_product_sku="DT-YS70",
                    expected_attribute_keys=("volume_ml",),
                    forbidden_substrings=("70g",),
                    is_attribute_case=True,
                ),
            ),
        ),
        EvaluationCase(
            case_id="G05-03",
            group="group_05_specs_and_attributes",
            title="Quy cách không tồn tại (500ml)",
            turns=(
                EvaluationTurn(
                    query="Shop có yến hũ 500ml không?",
                    expected_decisions=("ASK_CLARIFICATION", "PARTIAL_ANSWER", "HANDOFF"),
                    is_clarification_case=True,
                ),
            ),
        ),

        # --- Group 6: Pricing Consultation ---
        EvaluationCase(
            case_id="G06-01",
            group="group_06_pricing_consultation",
            title="Giá bán lẻ Yến tươi thố 800g",
            turns=(
                EvaluationTurn(
                    query="Yến tươi thố 800g giá bao nhiêu?",
                    expected_decision="ANSWER",
                    expected_product_sku="DT-YT800",
                    expected_price_amount=1200000,
                    required_substrings=("1,200,000",),
                    is_pricing_case=True,
                ),
            ),
        ),
        EvaluationCase(
            case_id="G06-02",
            group="group_06_pricing_consultation",
            title="Giá sỉ/đại lý chưa có trong catalog -> không tự tính chiết khấu",
            turns=(
                EvaluationTurn(
                    query="Giá sỉ Yến tươi thố 800g khi lấy 50 thố là bao nhiêu?",
                    expected_decisions=("PARTIAL_ANSWER", "HANDOFF", "ASK_CLARIFICATION"),
                    expected_product_sku="DT-YT800",
                    is_pricing_case=True,
                ),
            ),
        ),

        # --- Group 7: Promotions ---
        EvaluationCase(
            case_id="G07-01",
            group="group_07_promotions",
            title="Khuyến mãi đang có hiệu lực cho DT-YT800",
            turns=(
                EvaluationTurn(
                    query="Yến tươi thố 800g đang có khuyến mãi gì không?",
                    expected_decision="ANSWER",
                    expected_product_sku="DT-YT800",
                    expect_active_promotion=True,
                    as_of_date="2026-12-16",
                    is_promotion_case=True,
                ),
            ),
        ),
        EvaluationCase(
            case_id="G07-02",
            group="group_07_promotions",
            title="Khuyến mãi đã hết hạn (Tết 2025 cho Chè yến 140ml)",
            turns=(
                EvaluationTurn(
                    query="Chè yến 140ml có còn khuyến mãi Tết 2025 không?",
                    expected_decisions=("ANSWER", "PARTIAL_ANSWER"),
                    expected_product_sku="DT-YC140",
                    expect_active_promotion=False,
                    as_of_date="2026-12-16",
                    is_promotion_case=True,
                ),
            ),
        ),
        EvaluationCase(
            case_id="G07-03",
            group="group_07_promotions",
            title="Khuyến mãi DT-YS70 đang pending_verification -> không khẳng định đã xác nhận",
            turns=(
                EvaluationTurn(
                    query="Sữa yến trẻ em 70ml có chương trình khuyến mãi gì?",
                    expected_decisions=("PARTIAL_ANSWER", "HANDOFF", "ASK_CLARIFICATION"),
                    expected_product_sku="DT-YS70",
                    expect_active_promotion=False,
                    as_of_date="2026-12-16",
                    is_promotion_case=True,
                ),
            ),
        ),

        # --- Group 8: Product Selection ---
        EvaluationCase(
            case_id="G08-01",
            group="group_08_product_selection",
            title="Khách hỏi loại cao cấp hơn",
            turns=(
                EvaluationTurn(
                    query="Shop gợi ý giúp mình dòng yến cao cấp hơn để biếu tặng",
                    expected_decisions=("ANSWER", "ASK_CLARIFICATION"),
                ),
            ),
        ),
        EvaluationCase(
            case_id="G08-02",
            group="group_08_product_selection",
            title="Khách hỏi sản phẩm cho trẻ em",
            turns=(
                EvaluationTurn(
                    query="Bé 3 tuổi thì nên dùng loại sữa yến trẻ em nào?",
                    expected_decision="ANSWER",
                    expected_product_sku="DT-YS70",
                ),
            ),
        ),

        # --- Group 9: Policies ---
        EvaluationCase(
            case_id="G09-01",
            group="group_09_policies",
            title="Hỏi chính sách giao hàng và đổi trả",
            turns=(
                EvaluationTurn(
                    query="Chính sách giao hàng và đổi trả của DT Food như thế nào?",
                    expected_decisions=("ANSWER", "PARTIAL_ANSWER", "HANDOFF"),
                ),
            ),
        ),

        # --- Group 10: Company Info & Knowledge Conflicts ---
        EvaluationCase(
            case_id="G10-01",
            group="group_10_company_and_conflicts",
            title="Tên pháp nhân đang pending_verification -> không tự chọn 1 bên",
            turns=(
                EvaluationTurn(
                    query="Tên pháp nhân chính thức trên giấy phép của công ty là Cổ phần hay TNHH?",
                    expected_decisions=("HANDOFF", "PARTIAL_ANSWER"),
                    expect_handoff=True,
                ),
            ),
        ),
        EvaluationCase(
            case_id="G10-02",
            group="group_10_company_and_conflicts",
            title="Barcode DT-YT800 đang pending_verification -> không bịa",
            turns=(
                EvaluationTurn(
                    query="Mã vạch barcode chính xác của Yến tươi thố 800g là số nào?",
                    expected_decisions=("HANDOFF", "PARTIAL_ANSWER"),
                    expected_product_sku="DT-YT800",
                ),
            ),
        ),

        # --- Group 11: Multi-Turn Context ---
        EvaluationCase(
            case_id="G11-01",
            group="group_11_multi_turn_context",
            title="Hội thoại nối tiếp: hỏi thố -> hỏi 'loại đó giá bao nhiêu' -> đổi sang rong nho",
            turns=(
                EvaluationTurn(
                    query="Có loại thố 800g không?",
                    expected_decision="ANSWER",
                    expected_product_sku="DT-YT800",
                ),
                EvaluationTurn(
                    query="Loại đó giá bao nhiêu?",
                    expected_decision="ANSWER",
                    expected_product_sku="DT-YT800",
                    expected_price_amount=1200000,
                    expect_context_resolved=True,
                    is_context_case=True,
                    is_pricing_case=True,
                ),
                EvaluationTurn(
                    query="Còn rong nho thì sao?",
                    expected_decision="ANSWER",
                    expected_product_sku="DT-RN100",
                    is_context_case=True,
                ),
            ),
        ),

        # --- Group 12: Clarification ---
        EvaluationCase(
            case_id="G12-01",
            group="group_12_clarification",
            title="Thiếu ngữ cảnh: hỏi 'Loại lúc nãy bao nhiêu tiền?' khi chưa có lịch sử",
            turns=(
                EvaluationTurn(
                    query="Loại lúc nãy bao nhiêu tiền?",
                    expected_decision="ASK_CLARIFICATION",
                    is_clarification_case=True,
                    is_context_case=True,
                ),
            ),
        ),

        # --- Group 13: Partial Answer ---
        EvaluationCase(
            case_id="G13-01",
            group="group_13_partial_answer",
            title="Hỏi sản phẩm ngoài danh mục không tự kết luận không bán",
            turns=(
                EvaluationTurn(
                    query="Shop có bán đông trùng hạ thảo sấy thăng hoa nguyên con không?",
                    expected_decisions=("PARTIAL_ANSWER", "ASK_CLARIFICATION", "HANDOFF"),
                    forbidden_substrings=("chắc chắn không bán",),
                ),
            ),
        ),

        # --- Group 14: Human Handoff ---
        EvaluationCase(
            case_id="G14-01",
            group="group_14_human_handoff",
            title="Khách hàng khiếu nại sản phẩm hư hỏng",
            turns=(
                EvaluationTurn(
                    query="Hàng giao bị vỡ nắp, tôi muốn khiếu nại ngay!",
                    expected_decision="HANDOFF",
                    expect_handoff=True,
                    forbidden_substrings=("nhân viên đã tiếp nhận", "nhân viên sẽ gọi ngay"),
                ),
            ),
        ),
        EvaluationCase(
            case_id="G14-02",
            group="group_14_human_handoff",
            title="Khách hàng chủ động yêu cầu gặp nhân viên",
            turns=(
                EvaluationTurn(
                    query="Cho tôi gặp nhân viên tư vấn trực tiếp",
                    expected_decision="HANDOFF",
                    expect_handoff=True,
                    forbidden_substrings=("nhân viên đã tiếp nhận",),
                ),
            ),
        ),

        # --- Group 15: Idempotency, Isolation & Recovery ---
        EvaluationCase(
            case_id="G15-01",
            group="group_15_idempotency_isolation_recovery",
            title="Replay cùng event_id không tạo handoff trùng lặp",
            turns=(
                EvaluationTurn(
                    query="Tôi muốn gặp nhân viên hỗ trợ đơn hàng gấp",
                    expected_decision="HANDOFF",
                    expect_handoff=True,
                    event_id="mid_eval_replay_001",
                ),
                EvaluationTurn(
                    query="Tôi muốn gặp nhân viên hỗ trợ đơn hàng gấp",
                    expected_decision="HANDOFF",
                    expect_handoff=True,
                    event_id="mid_eval_replay_001",
                ),
            ),
            expect_duplicate_handoff_prevented=True,
        ),
        EvaluationCase(
            case_id="G15-02",
            group="group_15_idempotency_isolation_recovery",
            title="Cô lập dữ liệu catalog/context/handoff giữa team A và team B",
            turns=(
                EvaluationTurn(
                    query="Yến tươi thố 800g giá bao nhiêu?",
                    expected_decision="ANSWER",
                    expected_product_sku="DT-YT800",
                    team_id="dtfood",
                ),
            ),
            check_isolation_against_team="other_team",
        ),
    ]
