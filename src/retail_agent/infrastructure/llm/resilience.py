"""Keeps LLM calls working when Gemini is busy, slow or down.

The free tier hits rate limits easily, so this matters more than usual. Three
things stack up here:

1. **Retry with backoff.** A temporary failure (429, 5xx, timeout) is retried
   a couple of times with exponential backoff and jitter. If Gemini says how
   long to wait, we wait that long instead, unless it's longer than we're
   willing to keep someone waiting, in which case we move on. While there's
   another model to try, we only spend a few seconds on retries: an overloaded
   model tends to stay overloaded, and the person is waiting.
2. **Model fallback.** If the main model still fails, the same request goes to
   the fallback model (Flash-Lite by default, which has higher free limits).
3. **Circuit breaker.** After a few failures in a row a model is skipped for a
   while, so we don't make every question wait through retries on a model
   that's clearly down. After the cool-down one test call is let through, and
   if that fails too the next cool-down is twice as long.

A bad API key stops everything straight away, since no amount of retrying or
switching models will fix it.
"""

import logging
import random
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum

from retail_agent.application.llm import LLMClient, LLMRequest, LLMResponse
from retail_agent.shared.errors import ExternalServiceError, RateLimitedError

logger = logging.getLogger(__name__)


class BreakerState(StrEnum):
    CLOSED = "closed"  # all good, calls go through
    OPEN = "open"  # failing, calls are skipped
    HALF_OPEN = "half_open"  # cool-down over, one test call allowed


class CircuitBreaker:
    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        reset_after: float = 60.0,
        max_reset_after: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._threshold = failure_threshold
        self._first_reset = reset_after
        self._reset_after = reset_after
        # How far the cool-down can grow. By default it doesn't.
        self._max_reset = max_reset_after or reset_after
        self._clock = clock
        self._failures = 0
        self._opened_at: float | None = None

    @property
    def state(self) -> BreakerState:
        if self._opened_at is None:
            return BreakerState.CLOSED
        if self._clock() - self._opened_at >= self._reset_after:
            return BreakerState.HALF_OPEN
        return BreakerState.OPEN

    def allows_call(self) -> bool:
        return self.state is not BreakerState.OPEN

    def record_success(self) -> None:
        self._failures = 0
        self._opened_at = None
        self._reset_after = self._first_reset

    def record_failure(self) -> None:
        self._failures += 1
        if self.state is BreakerState.HALF_OPEN:
            self._reset_after = min(self._reset_after * 2, self._max_reset)
            self._opened_at = self._clock()
        elif self._failures >= self._threshold:
            self._opened_at = self._clock()


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    retries: int = 2
    base_delay: float = 1.0
    # The longest we'll wait between attempts before giving up on this model.
    max_delay: float = 20.0
    # No more retries once a model has taken this long. It's short while there's
    # another model to switch to, and longer when this one is the last hope.
    patience: float = 8.0
    last_patience: float = 30.0

    def backoff(self, attempt: int, rng: Callable[[], float]) -> float:
        # "Full jitter": a random wait up to the exponential cap, so retries
        # from many clients don't all land at the same moment.
        cap = min(self.max_delay, self.base_delay * 2.0**attempt)
        return float(cap * rng())


@dataclass(frozen=True, slots=True)
class NamedModel:
    name: str
    client: LLMClient


class ResilientLLM:
    def __init__(
        self,
        models: Sequence[NamedModel],
        *,
        policy: RetryPolicy = RetryPolicy(),
        breakers: dict[str, CircuitBreaker] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        rng: Callable[[], float] = random.random,
    ) -> None:
        if not models:
            raise ValueError("At least one model is needed.")
        self._models = tuple(models)
        self._policy = policy
        # Only models with a fallback get a growing cool-down. The last one should be
        # tried again soon, because nothing else can answer.
        self._breakers = breakers or {
            m.name: CircuitBreaker(max_reset_after=None if m is models[-1] else 600.0)
            for m in models
        }
        self._sleep = sleep
        self._clock = clock
        self._rng = rng

    def breaker(self, name: str) -> CircuitBreaker:
        return self._breakers.setdefault(name, CircuitBreaker())

    def generate(self, request: LLMRequest) -> LLMResponse:
        tried: list[str] = []
        last_error: ExternalServiceError | None = None
        available: list[NamedModel] = []
        for model in self._models:
            if self.breaker(model.name).allows_call():
                available.append(model)
            else:
                logger.warning("skipping %s, its circuit breaker is open", model.name)

        for model in available:
            breaker = self.breaker(model.name)
            tried.append(model.name)
            is_test_call = breaker.state is BreakerState.HALF_OPEN
            try:
                response = self._with_retries(
                    model,
                    request,
                    retries=0 if is_test_call else self._policy.retries,
                    patience=(
                        self._policy.last_patience
                        if model is available[-1]
                        else self._policy.patience
                    ),
                )
            except ExternalServiceError as error:
                breaker.record_failure()
                last_error = error
                logger.warning("%s failed for %s: %s", model.name, request.purpose, error.detail)
                continue
            breaker.record_success()
            return replace(response, attempts=tuple(tried))

        if last_error is None:
            raise ExternalServiceError(
                "gemini", "every model's circuit breaker is open", retryable=True
            )
        raise last_error

    def _with_retries(
        self, model: NamedModel, request: LLMRequest, *, retries: int, patience: float
    ) -> LLMResponse:
        attempt = 0
        started = self._clock()
        while True:
            try:
                return model.client.generate(request)
            except ExternalServiceError as error:
                if not error.retryable or attempt >= retries:
                    raise
                wait = self._wait_before_retry(error, attempt)
                if wait is None or self._clock() - started + wait > patience:
                    raise
                logger.info(
                    "retrying %s in %.1fs (attempt %d): %s",
                    model.name,
                    wait,
                    attempt + 2,
                    error.detail,
                )
                self._sleep(wait)
                attempt += 1

    def _wait_before_retry(self, error: ExternalServiceError, attempt: int) -> float | None:
        if isinstance(error, RateLimitedError) and error.retry_after is not None:
            if error.retry_after > self._policy.max_delay:
                return None  # quicker to try the fallback model than to wait this out
            return error.retry_after
        return self._policy.backoff(attempt, self._rng)
