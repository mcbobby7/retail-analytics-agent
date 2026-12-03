"""/trace and /stats: looking under the hood from inside the chat.

``/trace`` shows what happened for an answer: each step, LLM call and query,
how long it took, and what failed. ``/trace full`` adds the messages sent to
the model, its replies, and the SQL, which is usually where the "why" is.
Every answer's footer has its trace id, so ``/trace trc_...`` pulls up an
older one.

``/stats`` shows the agent-level metrics for the last few days. The CEO sees
everyone's questions; a brand manager sees their own.

You can only open your own traces. They contain your questions and the data
that came back, which another manager shouldn't see.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from rich.console import Group
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from retail_agent.application.metrics import AgentMetrics, aggregate
from retail_agent.application.tracing import Span, SpanKind, Trace, TraceStore
from retail_agent.domain.access import Role
from retail_agent.interfaces.cli.chat import ChatLoop

DEFAULT_DAYS = 7
MAX_DAYS = 90


def _now() -> datetime:
    return datetime.now().astimezone()


def _bytes(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    size = n / 1024
    for unit in ("KB", "MB"):
        if size < 1024:
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def _ms(value: float) -> str:
    return f"{value / 1000:.1f}s" if value >= 1000 else f"{value:.0f}ms"


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else many or one + 's'}"


def _pct(value: float) -> str:
    return f"{value:.0%}"


def span_detail(s: Span) -> str:
    a = s.attributes
    if s.kind is SpanKind.LLM:
        if "model" not in a:
            return s.error
        models = " -> ".join(a.get("attempts") or [a["model"]])
        return f"{models}, {a.get('input_tokens', 0)} in / {a.get('output_tokens', 0)} out"
    if s.kind is SpanKind.QUERY:
        if not s.ok:
            return s.error
        detail = f"{a.get('rows', 0)} rows, {_bytes(int(a.get('bytes', 0)))}"
        return f"{detail}, cut at row limit" if a.get("truncated") else detail
    return s.error


@dataclass
class ObservabilityCommands:
    loop: ChatLoop
    traces: TraceStore
    now: Callable[[], datetime] = field(default=_now)

    def install(self) -> None:
        self.loop.add_command(
            "/trace", "what happened behind an answer: /trace [id|list] [full]", self.trace
        )
        self.loop.add_command(
            "/stats", f"how the agent is doing: /stats [days, default {DEFAULT_DAYS}]", self.stats
        )

    # --- /trace ---

    def trace(self, argument: str) -> None:
        words = argument.split()
        full = "full" in words
        words = [w for w in words if w != "full"]
        if words and words[0] == "list":
            self._list()
            return
        trace_id = words[0] if words else self._last_trace_id()
        if trace_id is None:
            self.loop.console.print("[dim]No answers yet. Ask a question first.[/]")
            return
        trace = self.traces.get(trace_id)
        if trace is None or trace.user_id != self.loop.session.user.id:
            # Same message either way, so ids of other people's traces can't be probed.
            self.loop.console.print(f"[yellow]I can't find a trace called {trace_id}.[/]")
            return
        self.loop.console.print(self.render(trace, full=full))

    def _last_trace_id(self) -> str | None:
        reply = self.loop.last_reply
        return reply.trace_id if reply is not None else None

    def _list(self) -> None:
        recent = self.traces.recent(self.loop.session.user.id)
        if not recent:
            self.loop.console.print("[dim]No traces yet.[/]")
            return
        table = Table(title="Your recent questions", title_justify="left")
        for column in ("trace", "when", "status", "time", "question"):
            table.add_column(column)
        for t in recent:
            table.add_row(
                t.id,
                t.started_at.astimezone().strftime("%d %b %H:%M"),
                t.status,
                _ms(t.duration_ms),
                t.question if len(t.question) <= 60 else f"{t.question[:57]}...",
            )
        self.loop.console.print(table)

    @staticmethod
    def render(trace: Trace, *, full: bool = False) -> Panel:
        queries = _plural(trace.queries, "query", "queries")
        summary = Text.assemble(
            ("Question: ", "bold"),
            trace.question,
            "\n",
            ("Status: ", "bold"),
            trace.status,
            f"  ·  {_ms(trace.duration_ms)}  ·  {_plural(trace.llm_calls, 'LLM call')}  ·  "
            f"{trace.input_tokens + trace.output_tokens} tokens  ·  ~${trace.cost_usd:.4f}  ·  "
            f"{queries}, {_bytes(trace.bytes_processed)} scanned",
        )
        if trace.error:
            summary.append(f"\nError: {trace.error}", style="red")

        table = Table(expand=True, show_edge=False)
        for column, justify in (
            ("#", "right"),
            ("kind", "left"),
            ("name", "left"),
            ("time", "right"),
            ("", "left"),
            ("details", "left"),
        ):
            table.add_column(column, justify=justify)  # type: ignore[arg-type]
        for number, s in enumerate(trace.spans, 1):
            table.add_row(
                str(number),
                s.kind.value,
                s.name,
                _ms(s.duration_ms),
                Text("ok", "green") if s.ok else Text("failed", "red"),
                span_detail(s),
            )

        parts: list[object] = [summary, table]
        if full:
            parts.extend(_payloads(trace))
        return Panel(Group(*parts), title=f"Trace {trace.id}", border_style="blue")  # type: ignore[arg-type]

    # --- /stats ---

    def stats(self, argument: str) -> None:
        days = DEFAULT_DAYS
        if argument.strip():
            try:
                days = int(argument)
            except ValueError:
                days = 0
            if not 1 <= days <= MAX_DAYS:
                self.loop.console.print(
                    f"[yellow]Give a number of days from 1 to {MAX_DAYS}, e.g. /stats 30.[/]"
                )
                return
        user = self.loop.session.user
        everyone = user.role is Role.CEO
        summaries = self.traces.summaries(
            self.now() - timedelta(days=days), user_id=None if everyone else user.id
        )
        who = "everyone" if everyone else "your questions"
        self.loop.console.print(self.render_stats(aggregate(summaries), days, who))

    @staticmethod
    def render_stats(m: AgentMetrics, days: int, who: str) -> Panel:
        title = f"Last {days} day{'s' if days != 1 else ''}, {who}"
        if m.questions == 0:
            return Panel("No questions in this period yet.", title=title, border_style="blue")
        table = Table(show_header=False, show_edge=False, box=None, padding=(0, 2))
        table.add_column(style="bold")
        table.add_column()
        outcomes = ", ".join(f"{name} {n}" for name, n in m.by_status.items())
        rows = [
            ("Questions", str(m.questions)),
            ("Outcomes", outcomes),
            ("Answered", _pct(m.answer_rate)),
            ("Failed", _pct(m.failure_rate)),
            ("Latency", f"median {_ms(m.latency_p50_ms)}, p95 {_ms(m.latency_p95_ms)}"),
            ("LLM calls", f"{m.avg_llm_calls:.1f} per question"),
            ("Tokens", f"{m.input_tokens:,} in / {m.output_tokens:,} out"),
            ("Est. cost", f"${m.cost_usd:.4f} total, ${m.cost_per_question:.4f} per question"),
            ("BigQuery", f"{_bytes(m.bytes_processed)} scanned"),
            (
                "Self-correction",
                f"needed on {_pct(m.repair_rate)} of questions, "
                f"{_pct(m.repair_success_rate)} of those still got answered"
                if m.repaired
                else "not needed",
            ),
            ("Fallback model", f"used on {_pct(m.fallback_rate)} of questions"),
        ]
        if m.top_errors:
            rows.append(("Top errors", ", ".join(f"{e} ({n})" for e, n in m.top_errors)))
        for label, value in rows:
            table.add_row(label, value)
        return Panel(table, title=title, border_style="blue")


def _payloads(trace: Trace) -> list[object]:
    """The conversation with the model and the SQL, in the order it happened."""
    parts: list[object] = []
    for number, s in enumerate(trace.spans, 1):
        a = s.attributes
        if s.kind is SpanKind.LLM:
            parts.append(Text(f"\n#{number} {s.name}: sent", style="bold"))
            parts.append(Text(str(a.get("messages", "")), style="dim"))
            if a.get("response"):
                parts.append(Text(f"#{number} {s.name}: reply", style="bold"))
                parts.append(Text(str(a["response"])))
        elif s.kind is SpanKind.QUERY and a.get("sql"):
            parts.append(Text(f"\n#{number} {s.name}: {a.get('purpose', '')}", style="bold"))
            parts.append(Syntax(str(a["sql"]), "sql", word_wrap=True))
    return parts
