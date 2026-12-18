"""KPI metrics computation and threshold classification for Stage 6 evaluation."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any

from app.services.consultation.evaluation.evaluation_dataset import DEFAULT_KPI_TARGETS
from app.services.consultation.evaluation.evaluation_runner import (
    EvaluationRunResult,
    TurnExecutionResult,
)


@dataclass(frozen=True)
class KPIResult:
    """Single KPI measurement with pre-declared target and status."""

    name: str
    value: float | None
    sample_size: int
    target_op: str
    target_value: float
    unit: str
    status: str  # "KPI đạt" | "KPI chưa đạt" | "KPI chưa đủ dữ liệu để đánh giá"


@dataclass
class EvaluationMetricsSummary:
    """Full KPI summary across all 15 scenario groups."""

    total_cases: int
    passed_cases: int
    total_turns: int
    kpis: dict[str, KPIResult] = field(default_factory=dict)
    group_breakdown: dict[str, dict[str, Any]] = field(default_factory=dict)


def _percentile(sorted_vals: list[float], pct: float) -> float | None:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    rank = (pct / 100.0) * (len(sorted_vals) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return sorted_vals[lo]
    frac = rank - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _evaluate_kpi(
    name: str,
    value: float | None,
    sample_size: int,
    targets: dict[str, dict[str, Any]],
    *,
    min_samples: int = 1,
) -> KPIResult:
    spec = targets[name]
    op = str(spec["op"])
    target = float(spec["target"])
    unit = str(spec["unit"])

    if value is None or sample_size < min_samples:
        status = "KPI chưa đủ dữ liệu để đánh giá"
    elif op == ">=":
        status = "KPI đạt" if value >= target else "KPI chưa đạt"
    elif op == "<=":
        status = "KPI đạt" if value <= target else "KPI chưa đạt"
    else:
        status = "KPI chưa đủ dữ liệu để đánh giá"

    return KPIResult(
        name=name,
        value=round(value, 4) if value is not None else None,
        sample_size=sample_size,
        target_op=op,
        target_value=target,
        unit=unit,
        status=status,
    )


def compute_evaluation_metrics(
    run_result: EvaluationRunResult,
    targets: dict[str, dict[str, Any]] | None = None,
) -> EvaluationMetricsSummary:
    """Compute all 13+ Stage 6 KPIs from an EvaluationRunResult."""
    kpi_targets = targets or DEFAULT_KPI_TARGETS
    turns: list[TurnExecutionResult] = [
        t for c in run_result.cases for t in c.turn_results
    ]

    # 1. Decision accuracy
    dec_turns = [t for t in turns if t.expected_decisions]
    dec_acc = (sum(1 for t in dec_turns if t.decision_matched) / len(dec_turns)) if dec_turns else None

    # 2. Product matching accuracy
    prod_turns = [t for t in turns if t.product_matched is not None]
    prod_acc = (sum(1 for t in prod_turns if t.product_matched) / len(prod_turns)) if prod_turns else None

    # 3. Attribute matching accuracy
    attr_turns = [t for t in turns if t.attribute_matched is not None]
    attr_acc = (sum(1 for t in attr_turns if t.attribute_matched) / len(attr_turns)) if attr_turns else None

    # 4. Price accuracy
    price_turns = [t for t in turns if t.price_matched is not None]
    price_acc = (sum(1 for t in price_turns if t.price_matched) / len(price_turns)) if price_turns else None

    # 5. Promotion validity accuracy
    promo_turns = [t for t in turns if t.promotion_matched is not None]
    promo_acc = (sum(1 for t in promo_turns if t.promotion_matched) / len(promo_turns)) if promo_turns else None

    # 6. Context resolution accuracy
    ctx_turns = [t for t in turns if t.context_matched is not None]
    ctx_acc = (sum(1 for t in ctx_turns if t.context_matched) / len(ctx_turns)) if ctx_turns else None

    # 7. Clarification accuracy
    clar_turns = [t for t in turns if t.clarification_matched is not None]
    clar_acc = (sum(1 for t in clar_turns if t.clarification_matched) / len(clar_turns)) if clar_turns else None

    # 8 & 9. Handoff precision & recall (for turns with explicit expect_handoff)
    handoff_labeled = [t for t in turns if t.expect_handoff is not None]
    tp = sum(1 for t in handoff_labeled if t.handoff_triggered and t.expect_handoff is True)
    fp = sum(1 for t in handoff_labeled if t.handoff_triggered and t.expect_handoff is False)
    fn = sum(1 for t in handoff_labeled if (not t.handoff_triggered) and t.expect_handoff is True)
    handoff_precision = (tp / (tp + fp)) if (tp + fp) > 0 else None
    handoff_recall = (tp / (tp + fn)) if (tp + fn) > 0 else None

    # 10. Hallucination rate
    hall_rate = (sum(1 for t in turns if t.hallucination_detected) / len(turns)) if turns else None

    # 11. Duplicate handoff rate
    dup_rate = (
        (run_result.duplicate_handoff_count / run_result.duplicate_handoff_checks)
        if run_result.duplicate_handoff_checks > 0
        else None
    )

    # 12. Team isolation violations
    iso_val = float(run_result.isolation_violations) if run_result.isolation_checks > 0 else None

    # 13. Error rate & latencies
    err_rate = (sum(1 for t in turns if t.error is not None) / len(turns)) if turns else None
    latencies = sorted(t.latency_ms for t in turns)
    p50_ms = _percentile(latencies, 50.0)
    p95_ms = _percentile(latencies, 95.0)

    kpis = {
        "decision_accuracy": _evaluate_kpi("decision_accuracy", dec_acc, len(dec_turns), kpi_targets),
        "product_matching_accuracy": _evaluate_kpi("product_matching_accuracy", prod_acc, len(prod_turns), kpi_targets),
        "attribute_matching_accuracy": _evaluate_kpi("attribute_matching_accuracy", attr_acc, len(attr_turns), kpi_targets),
        "price_accuracy": _evaluate_kpi("price_accuracy", price_acc, len(price_turns), kpi_targets),
        "promotion_validity_accuracy": _evaluate_kpi("promotion_validity_accuracy", promo_acc, len(promo_turns), kpi_targets),
        "context_resolution_accuracy": _evaluate_kpi("context_resolution_accuracy", ctx_acc, len(ctx_turns), kpi_targets),
        "clarification_accuracy": _evaluate_kpi("clarification_accuracy", clar_acc, len(clar_turns), kpi_targets),
        "handoff_precision": _evaluate_kpi("handoff_precision", handoff_precision, tp + fp, kpi_targets),
        "handoff_recall": _evaluate_kpi("handoff_recall", handoff_recall, tp + fn, kpi_targets),
        "hallucination_rate": _evaluate_kpi("hallucination_rate", hall_rate, len(turns), kpi_targets),
        "duplicate_handoff_rate": _evaluate_kpi("duplicate_handoff_rate", dup_rate, run_result.duplicate_handoff_checks, kpi_targets),
        "team_isolation_violations": _evaluate_kpi("team_isolation_violations", iso_val, run_result.isolation_checks, kpi_targets),
        "error_rate": _evaluate_kpi("error_rate", err_rate, len(turns), kpi_targets),
        "p50_latency_ms": _evaluate_kpi("p50_latency_ms", p50_ms, len(latencies), kpi_targets),
        "p95_latency_ms": _evaluate_kpi("p95_latency_ms", p95_ms, len(latencies), kpi_targets),
    }

    # Per-group breakdown
    group_breakdown: dict[str, dict[str, Any]] = {}
    for case in run_result.cases:
        grp = group_breakdown.setdefault(
            case.group,
            {"total_cases": 0, "passed_cases": 0, "failed_case_ids": []},
        )
        grp["total_cases"] += 1
        if case.passed:
            grp["passed_cases"] += 1
        else:
            grp["failed_case_ids"].append(case.case_id)

    return EvaluationMetricsSummary(
        total_cases=run_result.total_cases,
        passed_cases=run_result.passed_cases,
        total_turns=run_result.total_turns,
        kpis=kpis,
        group_breakdown=group_breakdown,
    )
