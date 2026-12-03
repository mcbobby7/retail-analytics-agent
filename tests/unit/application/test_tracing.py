"""Spans land in the active trace, and nowhere outside one."""

from datetime import datetime

import pytest

from retail_agent.application.tracing import (
    Span,
    SpanKind,
    Trace,
    clip,
    collecting,
    record,
    span,
)

NOW = datetime(2026, 12, 2, 9, 0).astimezone()


def new_trace() -> Trace:
    return Trace("trc_1", "ceo", "conv_1", "Revenue?", NOW)


def test_spans_outside_a_trace_go_nowhere() -> None:
    record(Span(SpanKind.STEP, "plan", NOW, 1.0))
    with span(SpanKind.STEP, "plan"):
        pass  # nothing to assert beyond "doesn't blow up"


def test_a_span_is_timed_and_keeps_its_details() -> None:
    trace = new_trace()
    with collecting(trace), span(SpanKind.QUERY, "query_metrics", purpose="rev") as details:
        details["rows"] = 4

    (only,) = trace.spans
    assert only.kind is SpanKind.QUERY
    assert only.ok
    assert only.duration_ms >= 0
    assert dict(only.attributes) == {"purpose": "rev", "rows": 4}


def test_a_block_that_raises_is_recorded_as_failed() -> None:
    trace = new_trace()
    with collecting(trace), pytest.raises(ValueError), span(SpanKind.STEP, "plan"):
        raise ValueError("bad plan")

    assert not trace.spans[0].ok
    assert trace.spans[0].error == "ValueError: bad plan"


def test_a_block_can_mark_itself_failed_without_raising() -> None:
    trace = new_trace()
    with collecting(trace), span(SpanKind.QUERY, "run_sql") as details:
        details["_failed"] = True
        details["_error"] = "unknown column"

    assert not trace.spans[0].ok
    assert trace.spans[0].error == "unknown column"
    assert "_failed" not in trace.spans[0].attributes


def test_totals_come_from_the_spans() -> None:
    trace = new_trace()
    trace.spans = [
        Span(
            SpanKind.LLM,
            "plan",
            NOW,
            1,
            attributes={
                "input_tokens": 100,
                "output_tokens": 10,
                "cost_usd": 0.01,
                "attempts": ["main"],
            },
        ),
        Span(
            SpanKind.LLM,
            "repair",
            NOW,
            1,
            attributes={
                "input_tokens": 50,
                "output_tokens": 5,
                "cost_usd": 0.02,
                "attempts": ["main", "lite"],
            },
        ),
        Span(SpanKind.QUERY, "query_metrics", NOW, 1, attributes={"bytes": 1000}),
        Span(SpanKind.STEP, "plan", NOW, 1),
    ]

    assert trace.llm_calls == 2
    assert trace.queries == 1
    assert (trace.input_tokens, trace.output_tokens) == (150, 15)
    assert trace.cost_usd == pytest.approx(0.03)
    assert trace.bytes_processed == 1000
    assert trace.repairs == 1
    assert trace.fallback_used


def test_redacting_touches_every_piece_of_text() -> None:
    trace = new_trace()
    trace.question = "secret question"
    trace.spans = [
        Span(SpanKind.LLM, "plan", NOW, 1, error="secret", attributes={"m": "secret", "n": 3})
    ]

    hidden = trace.redacted(lambda text: text.replace("secret", "xx"))

    assert hidden.question == "xx question"
    assert hidden.spans[0].error == "xx"
    assert dict(hidden.spans[0].attributes) == {"m": "xx", "n": 3}
    assert trace.question == "secret question"


def test_long_payloads_are_clipped() -> None:
    assert clip("abc", 5) == "abc"
    assert clip("abcdefgh", 5) == "abcde... [3 more chars]"
