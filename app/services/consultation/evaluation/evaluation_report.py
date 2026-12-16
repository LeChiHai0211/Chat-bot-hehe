"""Markdown and JSON report generation for Stage 6 evaluation."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from app.services.consultation.evaluation.evaluation_metrics import EvaluationMetricsSummary
from app.services.consultation.evaluation.evaluation_runner import EvaluationRunResult


def generate_stage6_markdown_report(
    run_result: EvaluationRunResult,
    summary: EvaluationMetricsSummary,
    output_path: Path | None = None,
    *,
    e2e_summary: dict[str, Any] | None = None,
) -> str:
    """Render Stage 6 evaluation report in Markdown and optionally write to disk."""
    now_iso = datetime.now(timezone.utc).isoformat()
    lines: list[str] = [
        "# STAGE 6 – BÁO CÁO ĐÁNH GIÁ VÀ TÍCH HỢP HỆ THỐNG TƯ VẤN DT FOOD",
        "",
        f"- **Thời điểm chạy:** `{now_iso}`",
        "- **Môi trường đánh giá:** SQLite tạm cô lập, Fake Grounded LLM & Offline Embeddings (không chạm DB thật, FAISS thật, Messenger thật, Google Sheets thật).",
        f"- **Tổng số kịch bản (cases):** {summary.total_cases} | **Đạt:** {summary.passed_cases} | **Chưa đạt:** {summary.total_cases - summary.passed_cases}",
        f"- **Tổng số lượt hội thoại (turns):** {summary.total_turns}",
        "",
        "## 1. Bảng kết quả KPI",
        "",
        "| KPI | Giá trị thực đo | Số mẫu | Ngưỡng mục tiêu | Đơn vị | Trạng thái |",
        "| --- | --- | ---: | --- | --- | --- |",
    ]

    for kpi_name, kpi in summary.kpis.items():
        val_str = f"{kpi.value:.4f}" if kpi.value is not None else "N/A"
        target_str = f"{kpi.target_op} {kpi.target_value}"
        lines.append(
            f"| `{kpi_name}` | `{val_str}` | {kpi.sample_size} | `{target_str}` | {kpi.unit} | **{kpi.status}** |"
        )

    lines.extend([
        "",
        "## 2. Kết quả theo 15 nhóm kịch bản",
        "",
        "| Nhóm kịch bản | Tổng case | Đạt | Case chưa đạt |",
        "| --- | ---: | ---: | --- |",
    ])

    for group_name, grp in sorted(summary.group_breakdown.items()):
        failed_ids = ", ".join(grp["failed_case_ids"]) if grp["failed_case_ids"] else "Không"
        lines.append(
            f"| `{group_name}` | {grp['total_cases']} | {grp['passed_cases']} | {failed_ids} |"
        )

    failed_cases = [c for c in run_result.cases if not c.passed]
    lines.extend(["", "## 3. Chi tiết các trường hợp chưa đạt (nếu có)", ""])
    if not failed_cases:
        lines.append("- Tất cả các kịch bản trong bộ đánh giá 15 nhóm đều đạt.")
    else:
        for fc in failed_cases:
            lines.append(f"### `{fc.case_id}` — {fc.title} (`{fc.group}`)")
            if fc.isolation_violation:
                lines.append("- Vi phạm cô lập dữ liệu giữa các team.")
            if fc.duplicate_handoff_detected:
                lines.append("- Phát hiện tạo handoff trùng lặp.")
            for tr in fc.turn_results:
                if (
                    tr.error
                    or not tr.decision_matched
                    or tr.product_matched is False
                    or tr.attribute_matched is False
                    or tr.price_matched is False
                    or tr.promotion_matched is False
                    or tr.context_matched is False
                    or tr.hallucination_detected
                    or not tr.required_substrings_ok
                ):
                    lines.append(
                        f"- Turn {tr.turn_index} (`{tr.query}`): "
                        f"decision={tr.actual_decision} (expected={tr.expected_decisions}), "
                        f"sku={tr.matched_product_sku} (expected={tr.expected_product_sku}), "
                        f"attrs={tr.matched_attribute_keys}, "
                        f"prices={tr.actual_price_amounts}, "
                        f"promo={tr.active_promotion_found}, "
                        f"ctx_resolved={tr.context_resolved}, "
                        f"guardrail={tr.guardrail_passed} ({tr.guardrail_reason}), "
                        f"error={tr.error}"
                    )

    if e2e_summary:
        lines.extend(["", "## 4. Tóm tắt kiểm thử E2E & Độ ổn định", ""])
        for key, val in e2e_summary.items():
            lines.append(f"- **{key}:** `{val}`")

    lines.extend([
        "",
        "## 5. Bảo toàn dữ liệu chờ xác minh (`pending_verification`)",
        "",
        "- Không tự ý giải quyết 3 xung đột dữ liệu: tên pháp nhân (`Công ty Cổ phần DT FOOD` vs `Công ty TNHH DT Food`), barcode `DT-YT800`, và tình trạng CTKM `DT-YS70`.",
        "- Không tự thêm alias, giá bán, khuyến mãi hoặc chính sách ngoài dữ liệu được nạp trong môi trường đánh giá.",
        "",
    ])

    report_text = "\n".join(lines)
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(report_text, encoding="utf-8")
    return report_text


def export_evaluation_results_json(
    run_result: EvaluationRunResult,
    summary: EvaluationMetricsSummary,
    output_path: Path,
) -> dict[str, Any]:
    """Export raw benchmark results & KPI metrics as JSON."""
    payload: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "summary": {
            "total_cases": summary.total_cases,
            "passed_cases": summary.passed_cases,
            "total_turns": summary.total_turns,
            "kpis": {k: asdict(v) for k, v in summary.kpis.items()},
            "group_breakdown": summary.group_breakdown,
        },
        "cases": [asdict(c) for c in run_result.cases],
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload
