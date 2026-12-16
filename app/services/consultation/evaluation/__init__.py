"""Stage 6 Evaluation & Integration framework for DT Food Customer Consultation."""

from app.services.consultation.evaluation.evaluation_dataset import (
    DEFAULT_KPI_TARGETS,
    SCENARIO_GROUPS,
    EvaluationCase,
    EvaluationTurn,
    build_default_evaluation_dataset,
    seed_evaluation_catalog,
)
from app.services.consultation.evaluation.evaluation_metrics import (
    EvaluationMetricsSummary,
    KPIResult,
    compute_evaluation_metrics,
)
from app.services.consultation.evaluation.evaluation_report import (
    export_evaluation_results_json,
    generate_stage6_markdown_report,
)
from app.services.consultation.evaluation.evaluation_runner import (
    CaseExecutionResult,
    EvaluationRunResult,
    TurnExecutionResult,
    run_evaluation_suite,
)

__all__ = [
    "CaseExecutionResult",
    "DEFAULT_KPI_TARGETS",
    "EvaluationCase",
    "EvaluationMetricsSummary",
    "EvaluationRunResult",
    "EvaluationTurn",
    "KPIResult",
    "SCENARIO_GROUPS",
    "TurnExecutionResult",
    "build_default_evaluation_dataset",
    "compute_evaluation_metrics",
    "export_evaluation_results_json",
    "generate_stage6_markdown_report",
    "run_evaluation_suite",
    "seed_evaluation_catalog",
]
