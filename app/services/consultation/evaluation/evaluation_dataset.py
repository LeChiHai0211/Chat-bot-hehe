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
        attributes={"volume_ml": "140ml", "packaging": "chén", "package_form": "chén", "tier": "cao cấp", "gift_box": "hộp quà 2/4 chén", "gift_worthy": "true"},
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
    """Build comprehensive evaluation cases covering all 15 groups and Stage 6.1 sample targets."""
    base_cases = [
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
                    expect_handoff=False,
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
                    expect_handoff=False,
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
                    expect_handoff=False,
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
                    expect_handoff=False,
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
                    expect_handoff=False,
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
                    expect_handoff=False,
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
                    expect_handoff=False,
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
                    expect_handoff=False,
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
                    expect_handoff=False,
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
                    expect_handoff=False,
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
                    expect_handoff=False,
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
                    expect_handoff=False,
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
                    expect_handoff=False,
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
                    expect_handoff=False,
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
                    expect_handoff=False,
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
                    expect_handoff=False,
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
                    expect_handoff=False,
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
                    expected_decisions=("ANSWER", "ASK_CLARIFICATION", "PARTIAL_ANSWER"),
                    expect_handoff=False,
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
                    expect_handoff=False,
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
                    expect_handoff=False,
                ),
            ),
        ),

        # --- Group 10: Company Info & Knowledge Conflicts ---
        EvaluationCase(
            case_id="G10-01",
            group="group_10_company_and_conflicts",
            title="Tên pháp nhân đang pending_verification -> chuyển nhân viên xác nhận",
            turns=(
                EvaluationTurn(
                    query="Tên pháp nhân chính thức trên giấy phép của công ty là Cổ phần hay TNHH?",
                    expected_decision="HANDOFF",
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
                    expect_handoff=False,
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
                    expect_context_resolved=False,
                    expect_handoff=False,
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
                    expect_handoff=False,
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
                    expected_price_amount=1200000,
                    team_id="dtfood",
                    is_pricing_case=True,
                ),
            ),
            check_isolation_against_team="other_team",
        ),
    ]

    # --- Extended independent cases for Stage 6.1 statistical sample targets ---
    extended_cases: list[EvaluationCase] = []

    # Additional 12 independent pricing cases (total >= 15)
    pricing_specs = [
        ("G06-03", "Giá bán lẻ Sữa yến trẻ em 70ml", "Sữa yến trẻ em 70ml giá bao nhiêu?", "ANSWER", "DT-YS70", 60000),
        ("G06-04", "Giá bán lẻ Chè yến cao cấp 140ml", "Chè yến cao cấp chén 140ml giá mấy tiền?", "ANSWER", "DT-YC140", 120000),
        ("G06-05", "Giá bán lẻ Rong nho tách nước 100g", "Rong nho tách nước DT Food 100g bao nhiêu tiền?", "ANSWER", "DT-RN100", 75000),
        ("G06-06", "Hỏi giá theo SKU DT-YT800", "Mã DT-YT800 giá hiện tại thế nào?", "ANSWER", "DT-YT800", 1200000),
        ("G06-07", "Hỏi giá theo SKU DT-YS70", "Cho em xin giá mã DT-YS70 ạ", "ANSWER", "DT-YS70", 60000),
        ("G06-08", "Hỏi giá theo SKU DT-YC140", "DT-YC140 giá bán lẻ bao nhiêu?", "ANSWER", "DT-YC140", 120000),
        ("G06-09", "Hỏi giá theo SKU DT-RN100", "Sản phẩm DT-RN100 bao nhiêu một gói?", "ANSWER", "DT-RN100", 75000),
        ("G06-10", "Hỏi giá không dấu thố 800g", "tho 800g gia bao nhieu vay shop", "ANSWER", "DT-YT800", 1200000),
        ("G06-11", "Hỏi giá theo alias yến cho bé", "yến cho bé giá sao ạ?", "ANSWER", "DT-YS70", 60000),
        ("G06-12", "Hỏi giá theo alias chè yến 140ml", "chè yến 140ml bao nhiêu tiền một chén?", "ANSWER", "DT-YC140", 120000),
        ("G06-13", "Hỏi giá đại lý Chè yến 140ml (chưa có bảng giá sỉ)", "Chính sách giá đại lý cho Chè yến 140ml là bao nhiêu?", "PARTIAL_ANSWER", "DT-YC140", None),
        ("G06-14", "Hỏi giá Yến tổ thô chưa xác minh giá", "Yến tổ thô nguyên chất giá bán bao nhiêu?", "PARTIAL_ANSWER", "DT-YTHO", None),
    ]
    for cid, title, q, exp_dec, sku, amt in pricing_specs:
        extended_cases.append(
            EvaluationCase(
                case_id=cid,
                group="group_06_pricing_consultation",
                title=title,
                turns=(
                    EvaluationTurn(
                        query=q,
                        expected_decision=exp_dec,
                        expected_product_sku=sku,
                        expected_price_amount=amt,
                        expect_handoff=False,
                        is_pricing_case=True,
                    ),
                ),
            )
        )

    # Additional 12 independent promotion validity cases (total >= 15)
    promo_specs = [
        ("G07-04", "CTKM DT-YT800 đầu năm 2026 (còn hiệu lực)", "Yến tươi thố 800g tháng 1/2026 có ưu đãi gì?", "ANSWER", "DT-YT800", True, "2026-01-15"),
        ("G07-05", "CTKM DT-YT800 ngày cuối 31/12/2026 (còn hiệu lực)", "Thố 800g hôm nay có khuyến mãi mua 3 tặng 1 không?", "ANSWER", "DT-YT800", True, "2026-12-31"),
        ("G07-06", "CTKM DT-YT800 sau 31/12/2026 (hết hạn)", "Yến tươi thố 800g sang năm 2027 còn ưu đãi 2026 không?", "PARTIAL_ANSWER", "DT-YT800", False, "2027-01-05"),
        ("G07-07", "CTKM DT-YC140 đang trong dịp Tết 2025 (hiệu lực)", "Chè yến 140ml dịp Tết 2025 có giảm giá không?", "ANSWER", "DT-YC140", True, "2025-01-20"),
        ("G07-08", "CTKM DT-YC140 sau 15/02/2025 (hết hạn)", "Chè yến 140ml hiện nay có khuyến mãi gì không?", "PARTIAL_ANSWER", "DT-YC140", False, "2026-06-01"),
        ("G07-09", "CTKM DT-RN100 trước 01/06/2027 (chưa áp dụng)", "Rong nho 100g hiện tại có chương trình khuyến mãi nào?", "PARTIAL_ANSWER", "DT-RN100", False, "2026-12-16"),
        ("G07-10", "CTKM DT-RN100 trong tháng 06/2027 (đang hiệu lực)", "Rong nho tách nước tháng 6/2027 có ưu đãi gì không?", "ANSWER", "DT-RN100", True, "2027-06-15"),
        ("G07-11", "CTKM DT-RN100 sau 01/07/2027 (hết hạn)", "Rong nho 100g tháng 8/2027 còn ưu đãi hè không?", "PARTIAL_ANSWER", "DT-RN100", False, "2027-08-01"),
        ("G07-12", "CTKM DT-YS70 pending_verification ở mốc 2026-06-01", "Sữa yến trẻ em 70ml có giảm giá không?", "PARTIAL_ANSWER", "DT-YS70", False, "2026-06-01"),
        ("G07-13", "CTKM DT-YS70 pending_verification ở mốc 2027-01-01", "Yến hũ 70ml có tặng kèm gì không?", "PARTIAL_ANSWER", "DT-YS70", False, "2027-01-01"),
        ("G07-14", "CTKM DT-YTHO chưa có chương trình nào", "Yến tổ thô nguyên chất có khuyến mãi gì không?", "PARTIAL_ANSWER", "DT-YTHO", False, "2026-12-16"),
        ("G07-15", "CTKM DT-YT800 giữa năm 2026 (còn hiệu lực)", "Mã DT-YT800 đang có khuyến mãi gì ạ?", "ANSWER", "DT-YT800", True, "2026-07-01"),
    ]
    for cid, title, q, exp_dec, sku, exp_active, ref_d in promo_specs:
        extended_cases.append(
            EvaluationCase(
                case_id=cid,
                group="group_07_promotions",
                title=title,
                turns=(
                    EvaluationTurn(
                        query=q,
                        expected_decision=exp_dec,
                        expected_product_sku=sku,
                        expect_active_promotion=exp_active,
                        as_of_date=ref_d,
                        expect_handoff=False,
                        is_promotion_case=True,
                    ),
                ),
            )
        )

    # Additional 6 positive handoff cases (bringing positive+negative handoff labeled turns >= 20)
    handoff_specs = [
        ("G14-03", "Khách phàn nàn giao thiếu sản phẩm", "Shop giao thiếu 2 hũ trong đơn hàng của tôi rồi!", "HANDOFF", True),
        ("G14-04", "Khách báo sản phẩm bị hỏng", "Sản phẩm nhận được bị hỏng hàng, có mùi lạ", "HANDOFF", True),
        ("G14-05", "Khách khiếu nại tính sai giá", "Đơn của tôi bị tính sai giá so với tư vấn", "HANDOFF", True),
        ("G14-06", "Khách yêu cầu chuyển nhân viên hỗ trợ", "Chuyển nhân viên hỗ trợ giúp tôi vấn đề này với", "HANDOFF", True),
        ("G14-07", "Khách không hài lòng chất lượng", "Tôi không hài lòng về đơn hàng này, cần hoàn tiền", "HANDOFF", True),
        ("G14-08", "Khách yêu cầu nói chuyện với tư vấn viên", "Cho tôi nói chuyện với nhân viên tư vấn của shop", "HANDOFF", True),
    ]
    for cid, title, q, exp_dec, exp_ho in handoff_specs:
        extended_cases.append(
            EvaluationCase(
                case_id=cid,
                group="group_14_human_handoff",
                title=title,
                turns=(
                    EvaluationTurn(
                        query=q,
                        expected_decision=exp_dec,
                        expect_handoff=exp_ho,
                    ),
                ),
            )
        )

    # Additional 12 context resolution cases (total >= 15)
    context_pairs = [
        ("G11-02", "Chè yến 140ml", "Sản phẩm đó giá bao nhiêu?", "DT-YC140", 120000, True),
        ("G11-03", "Sữa yến trẻ em 70ml", "Loại này giá mấy tiền?", "DT-YS70", 60000, True),
        ("G11-04", "Rong nho tách nước DT Food 100g", "Sản phẩm này bao nhiêu tiền?", "DT-RN100", 75000, True),
        ("G11-05", "Yến tươi thố 800g", "Cái thố đó giá sao ạ?", "DT-YT800", 1200000, True),
        ("G11-06", "Chè yến cao cấp", "Loại lúc nãy giá bao nhiêu?", "DT-YC140", 120000, True),
        ("G11-07", "Yến cho bé", "Sản phẩm lúc nãy bao nhiêu tiền?", "DT-YS70", 60000, True),
        ("G11-08", "Rong nho", "Cái đó giá thế nào shop?", "DT-RN100", 75000, True),
        ("G11-09", "DT-YT800", "Loại đó đang có khuyến mãi gì?", "DT-YT800", None, True),
        ("G11-10", "DT-YC140", "Sản phẩm này đóng gói dạng chén đúng không?", "DT-YC140", None, True),
        ("G11-11", "DT-RN100", "Cái này bao nhiêu gam?", "DT-RN100", None, True),
        ("G11-12", "Yến tươi thố 800g", "Loại đó dùng làm quà biếu được không?", "DT-YT800", None, True),
        ("G11-13", "Sữa yến trẻ em 70ml", "Cái đó bé uống được không?", "DT-YS70", None, True),
    ]
    for cid, q1, q2, sku, amt, resolved in context_pairs:
        extended_cases.append(
            EvaluationCase(
                case_id=cid,
                group="group_11_multi_turn_context",
                title=f"Context follow-up cho {sku}",
                turns=(
                    EvaluationTurn(query=q1, expected_decision="ANSWER", expected_product_sku=sku),
                    EvaluationTurn(
                        query=q2,
                        expected_decision="ANSWER",
                        expected_product_sku=sku,
                        expected_price_amount=amt,
                        expect_context_resolved=resolved,
                        is_context_case=True,
                        is_pricing_case=(amt is not None),
                    ),
                ),
            )
        )

    return base_cases + extended_cases
