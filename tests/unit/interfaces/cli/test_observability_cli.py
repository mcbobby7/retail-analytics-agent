"""/trace and /stats in the chat."""

from collections.abc import Iterator
from datetime import datetime, timedelta

import pytest
from rich.console import Console

from retail_agent.application.agent.graph import AgentReply, AgentSession, ReplyStatus
from retail_agent.application.tracing import Span, SpanKind, Trace
from retail_agent.domain.access import User
from retail_agent.infrastructure.persistence.sqlite import open_database
from retail_agent.infrastructure.persistence.trace_store import SqliteTraceStore
from retail_agent.interfaces.cli.chat import ChatLoop
from retail_agent.interfaces.cli.observability import ObservabilityCommands, _bytes

NOW = datetime(2026, 12, 2, 9, 0).astimezone()
CEO = User.ceo("ceo", "Jordan Ellis")
SAM = User.manager("denim", "Sam Rivera", ["Levi's"])


def a_trace(trace_id: str, user: str = "denim", status: str = "answered", **kw: object) -> Trace:
    return Trace(
        id=trace_id,
        user_id=user,
        conversation_id="conv",
        question="Revenue by category?",
        started_at=NOW - timedelta(minutes=1),
        duration_ms=2300,
        status=status,
        answer="Jeans did well.",
        spans=[
            Span(SpanKind.STEP, "plan", NOW, 900),
            Span(
                SpanKind.LLM,
                "plan",
                NOW,
                850,
                attributes={
                    "model": "gemini-3.8-flash",
                    "attempts": ["gemini-3.8-flash"],
                    "input_tokens": 1200,
                    "output_tokens": 80,
                    "cost_usd": 0.0006,
                    "messages": "[user] Revenue by category?",
                    "response": '{"intent": "analysis"}',
                },
            ),
            Span(
                SpanKind.QUERY,
                "query_metrics",
                NOW,
                400,
                attributes={
                    "purpose": "revenue",
                    "sql": "SELECT SUM(x) FROM t",
                    "rows": 5,
                    "bytes": 3 * 1024**2,
                },
            ),
            Span(SpanKind.QUERY, "run_sql", NOW, 10, ok=False, error="unknown column foo"),
        ],
        **kw,  # type: ignore[arg-type]
    )


@pytest.fixture
def store() -> SqliteTraceStore:
    traces = SqliteTraceStore(open_database(":memory:"))
    traces.save(a_trace("trc_sam1"))
    traces.save(a_trace("trc_ceo1", user="ceo", status="failed", error="ExternalServiceError: x"))
    return traces


def run(
    lines: list[str], store: SqliteTraceStore, user: User = SAM, last: str | None = None
) -> str:
    feed: Iterator[str] = iter(lines)
    console = Console(record=True, width=140, force_terminal=False)

    def read(_: str) -> str:
        try:
            return next(feed)
        except StopIteration:
            raise EOFError from None

    loop = ChatLoop(_NoAgent(), AgentSession(user), console, read=read)
    if last:
        loop.last_reply = AgentReply("x", ReplyStatus.ANSWERED, trace_id=last)
    ObservabilityCommands(loop, store, now=lambda: NOW).install()
    loop.run()
    return console.export_text()


class _NoAgent:
    def ask(self, question: str, session: AgentSession) -> AgentReply:
        raise AssertionError("commands shouldn't reach the agent")


def test_trace_shows_the_last_answer_step_by_step(store: SqliteTraceStore) -> None:
    text = run(["/trace"], store, last="trc_sam1")

    assert "Trace trc_sam1" in text
    assert "Revenue by category?" in text
    assert "gemini-3.8-flash, 1200 in / 80 out" in text
    assert "5 rows, 3.0 MB" in text
    assert "unknown column foo" in text
    assert "failed" in text
    assert "SELECT SUM" not in text  # only with "full"


def test_trace_full_adds_the_messages_and_sql(store: SqliteTraceStore) -> None:
    text = run(["/trace trc_sam1 full"], store)

    assert '{"intent": "analysis"}' in text
    assert "SELECT SUM(x) FROM t" in text


def test_you_cant_open_someone_elses_trace(store: SqliteTraceStore) -> None:
    text = run(["/trace trc_ceo1"], store, user=SAM)

    assert "can't find a trace called trc_ceo1" in text
    assert "ExternalServiceError" not in text


def test_trace_before_any_question(store: SqliteTraceStore) -> None:
    assert "Ask a question first" in run(["/trace"], store)


def test_trace_list_shows_your_recent_questions(store: SqliteTraceStore) -> None:
    text = run(["/trace list"], store)

    assert "trc_sam1" in text
    assert "trc_ceo1" not in text


def test_stats_for_a_manager_cover_only_their_questions(store: SqliteTraceStore) -> None:
    text = run(["/stats"], store, user=SAM)

    assert "Last 7 days, your questions" in text
    assert "Questions" in text and "answered 1" in text
    assert "failed" not in text.split("Outcomes")[1].split("\n")[0]


def test_stats_for_the_ceo_cover_everyone(store: SqliteTraceStore) -> None:
    text = run(["/stats 30"], store, user=CEO)

    assert "Last 30 days, everyone" in text
    assert "answered 1, failed 1" in text
    assert "ExternalServiceError (1)" in text


def test_stats_with_nothing_to_show(store: SqliteTraceStore) -> None:
    text = run(["/stats 1"], SqliteTraceStore(open_database(":memory:")))

    assert "No questions in this period yet" in text


@pytest.mark.parametrize("arg", ["0", "abc", "1000"])
def test_stats_rejects_silly_periods(store: SqliteTraceStore, arg: str) -> None:
    assert "from 1 to 90" in run([f"/stats {arg}"], store)


def test_byte_sizes_read_naturally() -> None:
    assert _bytes(512) == "512 B"
    assert _bytes(2048) == "2.0 KB"
    assert _bytes(5 * 1024**3) == "5.0 GB"
