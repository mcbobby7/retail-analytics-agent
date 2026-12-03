"""Traces round-trip through SQLite with their spans and totals."""

from datetime import datetime, timedelta

from retail_agent.application.tracing import Span, SpanKind, Trace
from retail_agent.infrastructure.persistence.sqlite import open_database
from retail_agent.infrastructure.persistence.trace_store import SqliteTraceStore

NOW = datetime(2026, 12, 2, 9, 0).astimezone()


def trace(trace_id: str, user: str = "ceo", minutes: int = 0) -> Trace:
    return Trace(
        id=trace_id,
        user_id=user,
        conversation_id="conv_1",
        question="Revenue?",
        started_at=NOW + timedelta(minutes=minutes),
        duration_ms=1200.0,
        status="answered",
        answer="Lots.",
        spans=[
            Span(SpanKind.STEP, "plan", NOW, 900.0),
            Span(
                SpanKind.LLM,
                "plan",
                NOW,
                850.0,
                attributes={"input_tokens": 100, "output_tokens": 20, "attempts": ["main"]},
            ),
            Span(
                SpanKind.QUERY,
                "query_metrics",
                NOW,
                300.0,
                ok=False,
                error="bad",
                attributes={"bytes": 2048, "sql": "SELECT 1"},
            ),
        ],
    )


def store() -> SqliteTraceStore:
    return SqliteTraceStore(open_database(":memory:"))


def test_a_trace_comes_back_as_it_went_in() -> None:
    traces = store()
    original = trace("trc_1")

    traces.save(original)
    loaded = traces.get("trc_1")

    assert loaded is not None
    assert loaded.question == "Revenue?"
    assert loaded.status == "answered"
    assert [s.name for s in loaded.spans] == ["plan", "plan", "query_metrics"]
    assert loaded.spans[1].kind is SpanKind.LLM
    assert loaded.spans[2].error == "bad"
    assert not loaded.spans[2].ok
    assert loaded.spans[2].attributes["sql"] == "SELECT 1"
    assert loaded.input_tokens == 100
    assert loaded.bytes_processed == 2048


def test_unknown_ids_give_none() -> None:
    assert store().get("trc_nope") is None


def test_recent_is_newest_first_and_only_yours() -> None:
    traces = store()
    traces.save(trace("trc_old", minutes=0))
    traces.save(trace("trc_new", minutes=5))
    traces.save(trace("trc_sam", user="denim", minutes=10))

    assert [t.id for t in traces.recent("ceo")] == ["trc_new", "trc_old"]
    assert [t.id for t in traces.recent("ceo", limit=1)] == ["trc_new"]


def test_saving_again_replaces_rather_than_duplicates() -> None:
    traces = store()
    traces.save(trace("trc_1"))
    traces.save(trace("trc_1"))

    loaded = traces.get("trc_1")
    assert loaded is not None and len(loaded.spans) == 3


def test_summaries_since_a_time_optionally_for_one_user() -> None:
    traces = store()
    traces.save(trace("trc_old", minutes=-60))
    traces.save(trace("trc_ceo", minutes=0))
    traces.save(trace("trc_sam", user="denim", minutes=1))

    everyone = traces.summaries(NOW - timedelta(minutes=5))
    just_sam = traces.summaries(NOW - timedelta(minutes=5), user_id="denim")

    assert [s.id for s in everyone] == ["trc_ceo", "trc_sam"]
    assert [s.id for s in just_sam] == ["trc_sam"]
    assert everyone[0].input_tokens == 100
    assert everyone[0].bytes_processed == 2048
    assert everyone[0].fallback_used is False
