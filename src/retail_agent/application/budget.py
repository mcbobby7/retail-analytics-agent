"""Caps how many LLM calls one question can use.

The client asked for roughly 2-5 calls per question, to stay inside the free
tier and keep answers quick. A normal question uses two (plan, then answer).
Repairs and retries of the plan eat into the rest, and once the budget is gone
the question stops with a clear message instead of looping.

What counts is a call the agent asks for. Retries inside the resilience layer
are part of that one call, since the agent didn't ask for them; they're
recorded in ``attempts`` so they still show up in traces.

Every call, including ones that fail or get refused by the budget, is
recorded as an ``llm`` span on the active trace, with the messages sent and
the reply, so a bad answer can be traced back to what the model actually saw.
"""

from dataclasses import dataclass, field

from retail_agent.application.llm import LLMClient, LLMRequest, LLMResponse
from retail_agent.application.pricing import estimate_cost_usd
from retail_agent.application.tracing import SpanKind, clip, span
from retail_agent.shared.errors import LLMBudgetExceededError


@dataclass(frozen=True, slots=True)
class CallRecord:
    purpose: str
    model: str
    input_tokens: int
    output_tokens: int
    latency_ms: float
    attempts: tuple[str, ...]


@dataclass
class QuestionUsage:
    """Everything one question spent on the LLM, for the budget and for traces."""

    max_calls: int
    calls: list[CallRecord] = field(default_factory=list)

    @property
    def used(self) -> int:
        return len(self.calls)

    @property
    def remaining(self) -> int:
        return max(0, self.max_calls - self.used)

    @property
    def input_tokens(self) -> int:
        return sum(c.input_tokens for c in self.calls)

    @property
    def output_tokens(self) -> int:
        return sum(c.output_tokens for c in self.calls)


class BudgetedLLM:
    def __init__(self, inner: LLMClient, *, max_calls: int) -> None:
        if max_calls < 1:
            raise ValueError("max_calls must be at least 1.")
        self._inner = inner
        self._max_calls = max_calls
        self._usage = QuestionUsage(max_calls)

    @property
    def usage(self) -> QuestionUsage:
        return self._usage

    def start_question(self) -> QuestionUsage:
        self._usage = QuestionUsage(self._max_calls)
        return self._usage

    def generate(self, request: LLMRequest) -> LLMResponse:
        with span(SpanKind.LLM, request.purpose, **_request_details(request)) as details:
            if self._usage.remaining == 0:
                raise LLMBudgetExceededError(
                    f"used all {self._max_calls} LLM calls; refused '{request.purpose}'"
                )
            response = self._inner.generate(request)
            details.update(
                model=response.model,
                attempts=list(response.attempts),
                input_tokens=response.input_tokens,
                output_tokens=response.output_tokens,
                cost_usd=estimate_cost_usd(
                    response.model, response.input_tokens, response.output_tokens
                ),
                response=clip(response.text),
            )
        self._usage.calls.append(
            CallRecord(
                purpose=request.purpose,
                model=response.model,
                input_tokens=response.input_tokens,
                output_tokens=response.output_tokens,
                latency_ms=response.latency_ms,
                attempts=response.attempts,
            )
        )
        return response


def _request_details(request: LLMRequest) -> dict[str, object]:
    return {
        "system": clip(request.system),
        "messages": "\n\n".join(f"[{m.role}] {clip(m.text)}" for m in request.messages),
        "schema": request.response_schema.__name__ if request.response_schema else None,
    }
