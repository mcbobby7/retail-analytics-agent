"""Traces: a record of everything the agent did for one question.

A trace is the question, the reply, and a list of spans. A span is one thing
that happened along the way, with how long it took and whether it worked:

- ``step``: a node of the agent graph (guard, plan, execute, repair...)
- ``llm``: one call to the model, with tokens, cost, which models were tried,
  and the messages that went back and forth
- ``query``: one query against BigQuery, with the SQL, rows and bytes scanned

The agent opens a trace per question. Code deeper down (the LLM budget, the
tools) just calls ``record`` or uses ``span``, and the span lands in whichever
trace is active, so nothing has to be passed around. Outside a trace, both do
nothing.

Traces are what you read when an answer looks wrong. Their totals feed the
metrics in /stats.
"""

import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol

# Long prompts and replies are cut to this, to keep the trace store a sensible size.
MAX_PAYLOAD_CHARS = 4000


class SpanKind(StrEnum):
    STEP = "step"
    LLM = "llm"
    QUERY = "query"


@dataclass(frozen=True, slots=True)
class Span:
    kind: SpanKind
    name: str
    started_at: datetime
    duration_ms: float
    ok: bool = True
    error: str = ""
    attributes: Mapping[str, Any] = field(default_factory=dict)


@dataclass
class Trace:
    id: str
    user_id: str
    conversation_id: str
    question: str
    started_at: datetime
    duration_ms: float = 0.0
    status: str = ""
    answer: str = ""
    error: str = ""
    spans: list[Span] = field(default_factory=list)

    def of_kind(self, kind: SpanKind) -> list[Span]:
        return [s for s in self.spans if s.kind is kind]

    @property
    def llm_calls(self) -> int:
        return len(self.of_kind(SpanKind.LLM))

    @property
    def queries(self) -> int:
        return len(self.of_kind(SpanKind.QUERY))

    def _llm_total(self, key: str) -> Any:
        return sum(s.attributes.get(key, 0) for s in self.of_kind(SpanKind.LLM))

    @property
    def input_tokens(self) -> int:
        return int(self._llm_total("input_tokens"))

    @property
    def output_tokens(self) -> int:
        return int(self._llm_total("output_tokens"))

    @property
    def cost_usd(self) -> float:
        return float(self._llm_total("cost_usd"))

    @property
    def bytes_processed(self) -> int:
        return sum(int(s.attributes.get("bytes", 0)) for s in self.of_kind(SpanKind.QUERY))

    @property
    def repairs(self) -> int:
        return sum(1 for s in self.of_kind(SpanKind.LLM) if s.name == "repair")

    @property
    def fallback_used(self) -> bool:
        """Did any call need a second model, because the first one was down or rate limited?"""
        return any(len(s.attributes.get("attempts", ())) > 1 for s in self.of_kind(SpanKind.LLM))

    def redacted(self, hide: Callable[[str], str]) -> "Trace":
        """A copy with ``hide`` applied to every piece of free text, before it's stored."""
        spans = [
            replace(
                s,
                error=hide(s.error),
                attributes={
                    k: hide(v) if isinstance(v, str) else v for k, v in s.attributes.items()
                },
            )
            for s in self.spans
        ]
        return replace(
            self,
            question=hide(self.question),
            answer=hide(self.answer),
            error=hide(self.error),
            spans=spans,
        )


@dataclass(frozen=True, slots=True)
class TraceSummary:
    """The totals of one trace, without its spans. What metrics are built from."""

    id: str
    user_id: str
    started_at: datetime
    status: str
    error: str
    duration_ms: float
    llm_calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: float
    queries: int
    bytes_processed: int
    repairs: int
    fallback_used: bool


class TraceStore(Protocol):
    def save(self, trace: Trace) -> None: ...

    def get(self, trace_id: str) -> Trace | None: ...

    def recent(self, user_id: str, limit: int = 10) -> list[Trace]: ...

    def summaries(self, since: datetime, user_id: str | None = None) -> list[TraceSummary]: ...


_active: ContextVar[Trace | None] = ContextVar("active_trace", default=None)


def clip(text: str, limit: int = MAX_PAYLOAD_CHARS) -> str:
    return text if len(text) <= limit else f"{text[:limit]}... [{len(text) - limit} more chars]"


@contextmanager
def collecting(trace: Trace) -> Iterator[Trace]:
    """Make ``trace`` the one that spans get added to, for the length of the block."""
    token = _active.set(trace)
    try:
        yield trace
    finally:
        _active.reset(token)


def active() -> Trace | None:
    return _active.get()


def record(span: Span) -> None:
    trace = _active.get()
    if trace is not None:
        trace.spans.append(span)


@contextmanager
def span(kind: SpanKind, name: str, **attributes: Any) -> Iterator[dict[str, Any]]:
    """Time a block and record it. Add to the yielded dict to attach more details.

    If the block raises, the span is recorded as failed and the error carries on.
    """
    started_at = datetime.now().astimezone()
    start = time.perf_counter()
    details: dict[str, Any] = dict(attributes)
    try:
        yield details
    except Exception as error:
        record(Span(kind, name, started_at, _since(start), False, _describe(error), details))
        raise
    record(
        Span(
            kind,
            name,
            started_at,
            _since(start),
            not details.pop("_failed", False),
            str(details.pop("_error", "")),
            details,
        )
    )


def _since(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 1)


def _describe(error: Exception) -> str:
    detail = getattr(error, "detail", "") or str(error)
    return f"{type(error).__name__}: {detail}"
