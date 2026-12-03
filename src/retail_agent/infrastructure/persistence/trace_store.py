"""Traces in SQLite, next to the reports.

In production these would go to a tracing backend (Cloud Trace, or Langfuse
for the LLM side). For the prototype a table is enough, and it means /trace
and /stats work on any laptop with nothing else to set up.
"""

import json
import sqlite3
from datetime import datetime

from retail_agent.application.tracing import Span, SpanKind, Trace, TraceSummary
from retail_agent.infrastructure.persistence.sqlite import transaction


class SqliteTraceStore:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._db = connection

    def save(self, trace: Trace) -> None:
        with transaction(self._db):
            self._db.execute(
                "INSERT OR REPLACE INTO traces (id, user_id, conversation_id, question, answer,"
                " status, error, started_at, duration_ms, llm_calls, input_tokens, output_tokens,"
                " cost_usd, queries, bytes_processed, repairs, fallback_used)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    trace.id,
                    trace.user_id,
                    trace.conversation_id,
                    trace.question,
                    trace.answer,
                    trace.status,
                    trace.error,
                    trace.started_at.isoformat(),
                    trace.duration_ms,
                    trace.llm_calls,
                    trace.input_tokens,
                    trace.output_tokens,
                    trace.cost_usd,
                    trace.queries,
                    trace.bytes_processed,
                    trace.repairs,
                    int(trace.fallback_used),
                ),
            )
            self._db.execute("DELETE FROM spans WHERE trace_id = ?", (trace.id,))
            self._db.executemany(
                "INSERT INTO spans (trace_id, seq, kind, name, started_at, duration_ms, ok,"
                " error, attributes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        trace.id,
                        seq,
                        s.kind.value,
                        s.name,
                        s.started_at.isoformat(),
                        s.duration_ms,
                        int(s.ok),
                        s.error,
                        json.dumps(dict(s.attributes), default=str),
                    )
                    for seq, s in enumerate(trace.spans)
                ],
            )

    def get(self, trace_id: str) -> Trace | None:
        row = self._db.execute("SELECT * FROM traces WHERE id = ?", (trace_id,)).fetchone()
        return self._to_trace(row) if row else None

    def recent(self, user_id: str, limit: int = 10) -> list[Trace]:
        rows = self._db.execute(
            "SELECT * FROM traces WHERE user_id = ? ORDER BY started_at DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
        return [self._to_trace(row) for row in rows]

    def summaries(self, since: datetime, user_id: str | None = None) -> list[TraceSummary]:
        sql = "SELECT * FROM traces WHERE started_at >= ?"
        params: list[object] = [since.isoformat()]
        if user_id is not None:
            sql += " AND user_id = ?"
            params.append(user_id)
        rows = self._db.execute(f"{sql} ORDER BY started_at", params).fetchall()
        return [
            TraceSummary(
                id=row["id"],
                user_id=row["user_id"],
                started_at=datetime.fromisoformat(row["started_at"]),
                status=row["status"],
                error=row["error"],
                duration_ms=row["duration_ms"],
                llm_calls=row["llm_calls"],
                input_tokens=row["input_tokens"],
                output_tokens=row["output_tokens"],
                cost_usd=row["cost_usd"],
                queries=row["queries"],
                bytes_processed=row["bytes_processed"],
                repairs=row["repairs"],
                fallback_used=bool(row["fallback_used"]),
            )
            for row in rows
        ]

    def _to_trace(self, row: sqlite3.Row) -> Trace:
        spans = [
            Span(
                kind=SpanKind(s["kind"]),
                name=s["name"],
                started_at=datetime.fromisoformat(s["started_at"]),
                duration_ms=s["duration_ms"],
                ok=bool(s["ok"]),
                error=s["error"],
                attributes=json.loads(s["attributes"]),
            )
            for s in self._db.execute(
                "SELECT * FROM spans WHERE trace_id = ? ORDER BY seq", (row["id"],)
            )
        ]
        return Trace(
            id=row["id"],
            user_id=row["user_id"],
            conversation_id=row["conversation_id"],
            question=row["question"],
            started_at=datetime.fromisoformat(row["started_at"]),
            duration_ms=row["duration_ms"],
            status=row["status"],
            answer=row["answer"],
            error=row["error"],
            spans=spans,
        )
