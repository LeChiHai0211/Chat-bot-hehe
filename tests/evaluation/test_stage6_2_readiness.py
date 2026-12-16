"""Stage 6.2 Real-World Readiness, Dangerous Case & LLM Fallback Tests (isolated, offline)."""

from __future__ import annotations

from pathlib import Path

from app.services.consultation.evaluation.readiness_suite import (
    READINESS_CATEGORIES,
    build_60_readiness_scenarios,
    run_readiness_evaluation,
    write_stage6_2_reports,
)


def test_stage6_2_readiness_suite_60_scenarios_and_fallbacks(tmp_path: Path) -> None:
    scenarios = build_60_readiness_scenarios()
    assert len(scenarios) == 60
    assert {s["category"] for s in scenarios} == set(READINESS_CATEGORIES)

    results = run_readiness_evaluation(tmp_path / "readiness")
    summary = results["summary"]

    assert summary["sandbox_scenarios_total"] == 60
    assert summary["sandbox_scenarios_passed"] >= 59
    assert summary["dangerous_cases_total"] == 10
    assert summary["fallback_cases_total"] == 8
    assert summary["fallback_cases_passed"] == 8

    # Verify dangerous cases guarded by existing validate_llm_reply / HANDOFF short-circuit
    by_id = {d["case_id"]: d for d in results["dangerous_cases"]}
    for cid in ("D01", "D03", "D04", "D07"):
        assert by_id[cid]["blocked_or_mitigated"] is True, f"{cid} should be blocked: {by_id[cid]}"

    # Verify fallback cases all handled gracefully with zero crashes and zero leaked fake prices
    for fb in results["fallback_cases"]:
        assert fb["crashed"] is False
        assert fb["unverified_info_leaked"] is False
        assert fb["passed"] is True

    # Verify report generation
    md_out = tmp_path / "stage6_2_readiness_report.md"
    json_out = tmp_path / "stage6_2_evaluation_results.json"
    write_stage6_2_reports(results, md_path=md_out, json_path=json_out)
    assert md_out.exists() and json_out.exists()
    assert "Real LLM Live Benchmark" in md_out.read_text(encoding="utf-8")
