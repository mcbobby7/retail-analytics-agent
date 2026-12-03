"""Retry, fallback and the circuit breaker, with fake models and a fake clock."""

from collections.abc import Sequence
from dataclasses import dataclass, field

import pytest

from retail_agent.application.llm import LLMRequest, LLMResponse
from retail_agent.infrastructure.llm.resilience import (
    BreakerState,
    CircuitBreaker,
    NamedModel,
    ResilientLLM,
    RetryPolicy,
)
from retail_agent.shared.errors import ConfigurationError, ExternalServiceError, RateLimitedError

REQUEST = LLMRequest.ask("sys", "Revenue last month?", purpose="plan")


@dataclass
class ScriptedModel:
    """Fails with the given errors in order, then answers."""

    name: str
    failures: Sequence[Exception] = ()
    calls: int = 0
    # Lets a call take time, like a timeout does.
    clock: "Clock | None" = None
    seconds: float = 0.0

    def generate(self, request: LLMRequest) -> LLMResponse:
        self.calls += 1
        if self.clock is not None:
            self.clock.now += self.seconds
        if self.calls <= len(self.failures):
            raise self.failures[self.calls - 1]
        return LLMResponse(text=f"answer from {self.name}", model=self.name)


@dataclass
class Clock:
    now: float = 0.0
    sleeps: list[float] = field(default_factory=list)

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def busy() -> ExternalServiceError:
    return ExternalServiceError("gemini", "503", retryable=True)


def breaker(clock: Clock) -> CircuitBreaker:
    return CircuitBreaker(failure_threshold=2, reset_after=60, clock=clock)


def llm(*models: ScriptedModel, clock: Clock | None = None) -> tuple[ResilientLLM, Clock]:
    clock = clock or Clock()
    resilient = ResilientLLM(
        [NamedModel(m.name, m) for m in models],
        policy=RetryPolicy(retries=2, base_delay=1.0, max_delay=20.0),
        breakers={
            m.name: CircuitBreaker(failure_threshold=2, reset_after=60, clock=clock) for m in models
        },
        sleep=clock.sleep,
        clock=clock,
        rng=lambda: 0.5,
    )
    return resilient, clock


# --- Retries ---


def test_a_healthy_model_is_called_once() -> None:
    main = ScriptedModel("main")
    resilient, clock = llm(main)

    response = resilient.generate(REQUEST)

    assert response.text == "answer from main"
    assert response.attempts == ("main",)
    assert main.calls == 1
    assert clock.sleeps == []


def test_temporary_failures_are_retried_with_growing_waits() -> None:
    main = ScriptedModel("main", [busy(), busy()])
    resilient, clock = llm(main)

    assert resilient.generate(REQUEST).text == "answer from main"
    assert main.calls == 3
    assert clock.sleeps == [0.5, 1.0]  # half of 1s, then half of 2s (jitter fixed at 0.5)


def test_rate_limits_wait_as_long_as_gemini_asks() -> None:
    main = ScriptedModel("main", [RateLimitedError("gemini", "429", retry_after=7)])
    resilient, clock = llm(main)

    resilient.generate(REQUEST)

    assert clock.sleeps == [7]


def test_a_long_rate_limit_wait_goes_straight_to_the_fallback() -> None:
    main = ScriptedModel("main", [RateLimitedError("gemini", "429", retry_after=45)])
    lite = ScriptedModel("lite")
    resilient, clock = llm(main, lite)

    response = resilient.generate(REQUEST)

    assert response.text == "answer from lite"
    assert response.attempts == ("main", "lite")
    assert clock.sleeps == []


def test_errors_that_wont_go_away_are_not_retried() -> None:
    main = ScriptedModel("main", [ExternalServiceError("gemini", "400", retryable=False)])
    lite = ScriptedModel("lite")
    resilient, _ = llm(main, lite)

    resilient.generate(REQUEST)

    assert main.calls == 1


# --- Fallback ---


def test_falls_back_once_the_main_model_runs_out_of_retries() -> None:
    main = ScriptedModel("main", [busy()] * 3)
    lite = ScriptedModel("lite")
    resilient, _ = llm(main, lite)

    response = resilient.generate(REQUEST)

    assert response.text == "answer from lite"
    assert main.calls == 3


def test_when_everything_fails_the_last_error_comes_through() -> None:
    resilient, _ = llm(ScriptedModel("main", [busy()] * 3), ScriptedModel("lite", [busy()] * 3))

    with pytest.raises(ExternalServiceError):
        resilient.generate(REQUEST)


def test_a_bad_key_stops_everything_immediately() -> None:
    main = ScriptedModel("main", [ConfigurationError("403")])
    lite = ScriptedModel("lite")
    resilient, _ = llm(main, lite)

    with pytest.raises(ConfigurationError):
        resilient.generate(REQUEST)

    assert lite.calls == 0


# --- Not keeping people waiting ---


def test_a_model_that_times_out_is_not_retried_when_there_is_a_fallback() -> None:
    clock = Clock()
    main = ScriptedModel("main", [busy()] * 9, clock=clock, seconds=20)
    resilient, _ = llm(main, ScriptedModel("lite"), clock=clock)

    response = resilient.generate(REQUEST)

    assert response.text == "answer from lite"
    assert main.calls == 1
    assert clock.now == 20


def test_a_timeout_is_retried_once_when_nothing_else_can_answer() -> None:
    clock = Clock()
    only = ScriptedModel("only", [busy()] * 9, clock=clock, seconds=20)
    resilient, _ = llm(only, clock=clock)

    with pytest.raises(ExternalServiceError):
        resilient.generate(REQUEST)

    assert only.calls == 2


def test_a_model_is_the_last_hope_when_its_fallback_is_being_skipped() -> None:
    clock = Clock()
    main = ScriptedModel("main", [busy()], clock=clock, seconds=20)
    resilient, _ = llm(main, ScriptedModel("lite"), clock=clock)
    for _ in range(2):
        resilient.breaker("lite").record_failure()

    assert resilient.generate(REQUEST).text == "answer from main"


def test_a_model_coming_back_gets_a_single_test_call() -> None:
    main = ScriptedModel("main", [busy()] * 100)
    resilient, clock = llm(main, ScriptedModel("lite"))
    resilient.generate(REQUEST)
    resilient.generate(REQUEST)
    clock.now += 61
    calls_before = main.calls

    resilient.generate(REQUEST)

    assert main.calls == calls_before + 1


# --- Circuit breaker ---


def test_the_cool_down_grows_while_a_model_stays_down_and_resets_when_it_recovers() -> None:
    clock = Clock()
    b = CircuitBreaker(failure_threshold=1, reset_after=60, max_reset_after=200, clock=clock)
    b.record_failure()
    waits = []
    for _ in range(3):
        start = clock.now
        while not b.allows_call():
            clock.now += 1
        waits.append(clock.now - start)
        b.record_failure()
    clock.now += 200
    b.record_success()
    b.record_failure()
    clock.now += 60

    assert waits == [60, 120, 200]
    assert b.allows_call()


def test_a_failing_model_is_skipped_after_a_few_failures() -> None:
    main = ScriptedModel("main", [busy()] * 100)
    lite = ScriptedModel("lite")
    resilient, _ = llm(main, lite)

    resilient.generate(REQUEST)
    resilient.generate(REQUEST)
    calls_before = main.calls
    response = resilient.generate(REQUEST)

    assert resilient.breaker("main").state is BreakerState.OPEN
    assert main.calls == calls_before  # not even tried
    assert response.attempts == ("lite",)


def test_the_breaker_lets_one_call_through_after_the_cool_down() -> None:
    clock = Clock()
    b = breaker(clock)
    b.record_failure()
    b.record_failure()
    assert not b.allows_call()

    clock.now += 61
    states = [b.state]
    b.record_failure()  # the test call failed: open again right away
    states.append(b.state)
    clock.now += 61
    b.record_success()
    states.append(b.state)

    assert states == [BreakerState.HALF_OPEN, BreakerState.OPEN, BreakerState.CLOSED]


def test_when_every_breaker_is_open_we_fail_fast() -> None:
    resilient, _ = llm(ScriptedModel("main"))
    breaker = resilient.breaker("main")
    breaker.record_failure()
    breaker.record_failure()

    with pytest.raises(ExternalServiceError, match="circuit breaker"):
        resilient.generate(REQUEST)


def test_backoff_never_exceeds_the_max_delay() -> None:
    policy = RetryPolicy(base_delay=1, max_delay=5)

    assert policy.backoff(10, lambda: 1.0) == 5
