"""Agent metrics from trace totals."""

from datetime import datetime

import pytest

from retail_agent.application.metrics import aggregate, error_kind, percentile
from retail_agent.application.tracing import TraceSummary

NOW = datetime(2026, 12, 2, 9, 0).astimezone()


def summary(
    status: str = "answered",
    *,
    duration: float = 1000,
    calls: int = 2,
    repairs: int = 0,
    fallback: bool = False,
    error: str = "",
    cost: float = 0.001,
) -> TraceSummary:
    return TraceSummary(
        id="trc",
        user_id="ceo",
        started_at=NOW,
        status=status,
        error=error,
        duration_ms=duration,
        llm_calls=calls,
        input_tokens=100,
        output_tokens=10,
        cost_usd=cost,
        queries=1,
        bytes_processed=1000,
        repairs=repairs,
        fallback_used=fallback,
    )


def test_no_traces_means_zeros_not_errors() -> None:
    metrics = aggregate([])

    assert metrics.questions == 0
    assert metrics.answer_rate == 0.0
    assert metrics.repair_success_rate == 0.0
    assert metrics.cost_per_question == 0.0


def test_outcomes_are_counted_and_shared() -> None:
    metrics = aggregate(
        [summary(), summary(), summary("blocked", calls=0), summary("failed", error="X: y")]
    )

    assert metrics.questions == 4
    assert metrics.by_status == {"answered": 2, "blocked": 1, "failed": 1}
    assert metrics.answer_rate == 0.5
    assert metrics.failure_rate == 0.25
    assert metrics.avg_llm_calls == pytest.approx(1.5)


def test_totals_add_up() -> None:
    metrics = aggregate([summary(cost=0.01), summary(cost=0.03)])

    assert metrics.input_tokens == 200
    assert metrics.bytes_processed == 2000
    assert metrics.cost_usd == pytest.approx(0.04)
    assert metrics.cost_per_question == pytest.approx(0.02)


def test_self_correction_is_measured_by_how_repaired_questions_ended() -> None:
    metrics = aggregate(
        [summary(repairs=1), summary("failed", repairs=2, error="E: x"), summary(), summary()]
    )

    assert metrics.repaired == 2
    assert metrics.repair_rate == 0.5
    assert metrics.repair_success_rate == 0.5


def test_fallback_use_is_counted() -> None:
    assert aggregate([summary(fallback=True), summary()]).fallback_rate == 0.5


def test_top_errors_group_by_kind() -> None:
    metrics = aggregate(
        [
            summary("failed", error="ExternalServiceError: gemini 503"),
            summary("failed", error="ExternalServiceError: bigquery timeout"),
            summary("failed", error="LLMBudgetExceededError: used all 5"),
        ]
    )

    assert metrics.top_errors == [("ExternalServiceError", 2), ("LLMBudgetExceededError", 1)]


def test_latency_percentiles() -> None:
    metrics = aggregate([summary(duration=d) for d in range(100, 1100, 100)])

    assert metrics.latency_p50_ms == 500
    assert metrics.latency_p95_ms == 1000


@pytest.mark.parametrize(
    ("values", "pct", "expected"),
    [([], 50, 0.0), ([7], 95, 7), ([1, 2, 3, 4], 50, 2), ([1, 2, 3, 4], 100, 4)],
)
def test_percentile(values: list[float], pct: float, expected: float) -> None:
    assert percentile(values, pct) == expected


def test_error_kind() -> None:
    assert error_kind("ExternalServiceError: gemini 503") == "ExternalServiceError"
    assert error_kind("") == "unknown"
