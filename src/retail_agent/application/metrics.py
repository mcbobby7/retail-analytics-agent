"""Agent-level metrics, worked out from the stored traces.

These are the numbers that tell you whether the agent is healthy and, when
it isn't, where to start looking:

- **Outcomes**: how many questions were answered, asked for clarification,
  declined, blocked by the guard, refused by policy, or failed. A rising
  failure rate is the first alarm; a rising block rate may mean an attack or
  a guard rule that's too strict.
- **Latency**: median and p95 time to answer. p95 is what people complain about.
- **Cost**: LLM calls, tokens and estimated spend per question, and bytes
  scanned in BigQuery. Calls per question should sit around 2.
- **Self-correction**: how often a repair was needed, and how often the
  question still ended up answered. Lots of repairs means the planner prompt
  or the semantic layer is missing something.
- **Resilience**: how often the fallback model had to step in.
- **Top errors**: the most common failure reasons, to know what to fix first.

In production the same numbers would come from the tracing backend and feed
dashboards and alerts. Here they're computed on demand for /stats.
"""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field

from retail_agent.application.tracing import TraceSummary

_STATUSES = ("answered", "clarify", "declined", "blocked", "refused", "failed")


@dataclass(frozen=True, slots=True)
class AgentMetrics:
    questions: int = 0
    by_status: dict[str, int] = field(default_factory=dict)
    latency_p50_ms: float = 0.0
    latency_p95_ms: float = 0.0
    avg_llm_calls: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    bytes_processed: int = 0
    repaired: int = 0
    repaired_then_answered: int = 0
    fallback_used: int = 0
    top_errors: list[tuple[str, int]] = field(default_factory=list)

    def share(self, status: str) -> float:
        return self.by_status.get(status, 0) / self.questions if self.questions else 0.0

    @property
    def answer_rate(self) -> float:
        return self.share("answered")

    @property
    def failure_rate(self) -> float:
        return self.share("failed")

    @property
    def repair_rate(self) -> float:
        return self.repaired / self.questions if self.questions else 0.0

    @property
    def repair_success_rate(self) -> float:
        return self.repaired_then_answered / self.repaired if self.repaired else 0.0

    @property
    def fallback_rate(self) -> float:
        return self.fallback_used / self.questions if self.questions else 0.0

    @property
    def cost_per_question(self) -> float:
        return self.cost_usd / self.questions if self.questions else 0.0


def percentile(values: Sequence[float], pct: float) -> float:
    """Nearest-rank percentile. Good enough for dashboards, and exact on small samples."""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, round(pct / 100 * len(ordered) + 0.4999))
    return ordered[min(rank, len(ordered)) - 1]


def error_kind(error: str) -> str:
    """'ExternalServiceError: gemini 503 ...' -> 'ExternalServiceError'."""
    return error.split(":", 1)[0].strip() or "unknown"


def aggregate(traces: Sequence[TraceSummary], *, top: int = 5) -> AgentMetrics:
    if not traces:
        return AgentMetrics()
    statuses = Counter(t.status for t in traces)
    durations = [t.duration_ms for t in traces]
    repaired = [t for t in traces if t.repairs > 0]
    errors = Counter(error_kind(t.error) for t in traces if t.error)
    return AgentMetrics(
        questions=len(traces),
        by_status={s: statuses[s] for s in _STATUSES if statuses[s]}
        | {s: n for s, n in statuses.items() if s not in _STATUSES},
        latency_p50_ms=percentile(durations, 50),
        latency_p95_ms=percentile(durations, 95),
        avg_llm_calls=sum(t.llm_calls for t in traces) / len(traces),
        input_tokens=sum(t.input_tokens for t in traces),
        output_tokens=sum(t.output_tokens for t in traces),
        cost_usd=sum(t.cost_usd for t in traces),
        bytes_processed=sum(t.bytes_processed for t in traces),
        repaired=len(repaired),
        repaired_then_answered=sum(1 for t in repaired if t.status == "answered"),
        fallback_used=sum(1 for t in traces if t.fallback_used),
        top_errors=errors.most_common(top),
    )
