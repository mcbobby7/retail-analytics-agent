"""The per-question LLM call budget."""

import pytest

from retail_agent.application.budget import BudgetedLLM
from retail_agent.application.llm import LLMRequest, LLMResponse
from retail_agent.shared.errors import ExternalServiceError, LLMBudgetExceededError


class EchoModel:
    def __init__(self) -> None:
        self.calls = 0

    def generate(self, request: LLMRequest) -> LLMResponse:
        self.calls += 1
        return LLMResponse(
            text=request.purpose,
            model="main",
            input_tokens=100,
            output_tokens=20,
            attempts=("main", "lite"),
        )


class BrokenModel:
    def generate(self, request: LLMRequest) -> LLMResponse:
        raise ExternalServiceError("gemini", "down")


def ask(llm: BudgetedLLM, purpose: str) -> str:
    return llm.generate(LLMRequest.ask("sys", "q", purpose=purpose)).text


def test_calls_within_the_budget_go_through_and_are_recorded() -> None:
    llm = BudgetedLLM(EchoModel(), max_calls=3)
    usage = llm.start_question()

    ask(llm, "plan")
    ask(llm, "answer")

    assert [c.purpose for c in usage.calls] == ["plan", "answer"]
    assert (usage.used, usage.remaining) == (2, 1)
    assert (usage.input_tokens, usage.output_tokens) == (200, 40)
    assert usage.calls[0].attempts == ("main", "lite")


def test_going_over_the_budget_stops_the_question() -> None:
    inner = EchoModel()
    llm = BudgetedLLM(inner, max_calls=2)
    llm.start_question()
    ask(llm, "plan")
    ask(llm, "repair")

    with pytest.raises(LLMBudgetExceededError) as caught:
        ask(llm, "answer")

    assert inner.calls == 2  # the refused call never reached the model
    assert "smaller questions" in caught.value.user_message


def test_each_question_gets_a_fresh_budget() -> None:
    llm = BudgetedLLM(EchoModel(), max_calls=1)
    llm.start_question()
    ask(llm, "plan")

    llm.start_question()

    assert ask(llm, "plan") == "plan"


def test_failed_calls_dont_use_up_the_budget() -> None:
    llm = BudgetedLLM(BrokenModel(), max_calls=1)
    usage = llm.start_question()

    with pytest.raises(ExternalServiceError):
        ask(llm, "plan")

    assert usage.remaining == 1


def test_a_budget_of_zero_makes_no_sense() -> None:
    with pytest.raises(ValueError):
        BudgetedLLM(EchoModel(), max_calls=0)


def test_every_call_is_recorded_as_a_span_with_tokens_and_messages() -> None:
    from datetime import datetime

    from retail_agent.application.tracing import SpanKind, Trace, collecting

    trace = Trace("trc_1", "ceo", "conv", "q", datetime.now().astimezone())
    llm = BudgetedLLM(EchoModel(), max_calls=1)
    llm.start_question()

    with collecting(trace):
        ask(llm, "plan")
        with pytest.raises(LLMBudgetExceededError):
            ask(llm, "answer")

    ok, refused = trace.spans
    assert ok.kind is SpanKind.LLM and ok.ok
    assert ok.attributes["input_tokens"] == 100
    assert ok.attributes["attempts"] == ["main", "lite"]
    assert ok.attributes["response"] == "plan"
    assert "[user] q" in ok.attributes["messages"]
    assert not refused.ok
    assert "LLMBudgetExceededError" in refused.error
