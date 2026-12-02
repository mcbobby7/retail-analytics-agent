"""Saved reports in SQLite."""

import json
import sqlite3
from collections.abc import Sequence
from datetime import datetime

from retail_agent.domain.access import UserId
from retail_agent.domain.reports import (
    ConversationId,
    DeletionRequest,
    DeletionStatus,
    Report,
    ReportId,
)


class SqliteReportRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._db = connection

    def add(self, report: Report) -> None:
        with self._transaction():
            self._db.execute(
                "INSERT INTO reports (id, owner_id, conversation_id, title, body, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    report.id,
                    report.owner_id,
                    report.conversation_id,
                    report.title,
                    report.body,
                    report.created_at.isoformat(),
                ),
            )
            self._db.executemany(
                "INSERT INTO report_entities (report_id, entity) VALUES (?, ?)",
                [(report.id, entity) for entity in sorted(report.mentioned_entities)],
            )

    def get(self, report_id: ReportId) -> Report | None:
        row = self._db.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
        return self._to_report(row) if row else None

    def list_for_owner(self, owner_id: UserId) -> Sequence[Report]:
        rows = self._db.execute(
            "SELECT * FROM reports WHERE owner_id = ? ORDER BY created_at, id", (owner_id,)
        ).fetchall()
        return [self._to_report(row) for row in rows]

    def delete_confirmed(self, request: DeletionRequest, *, at: datetime) -> int:
        if request.status is not DeletionStatus.CONFIRMED:
            raise ValueError(f"Deletion {request.id} hasn't been confirmed.")
        placeholders = ", ".join("?" for _ in request.report_ids)
        with self._transaction():
            # The owner check is in the WHERE clause itself, so even a request built
            # with someone else's report ids can only ever delete your own.
            cursor = self._db.execute(
                f"DELETE FROM reports WHERE owner_id = ? AND id IN ({placeholders})",
                (request.requested_by, *request.report_ids),
            )
            deleted = cursor.rowcount
            self._db.execute(
                "INSERT INTO deletion_log"
                " (id, requested_by, criteria, report_ids, deleted, deleted_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    request.id,
                    request.requested_by,
                    request.criteria,
                    json.dumps(list(request.report_ids)),
                    deleted,
                    at.isoformat(),
                ),
            )
        return deleted

    # --- Helpers ---

    def _transaction(self) -> "_Transaction":
        return _Transaction(self._db)

    def _entities(self, report_id: str) -> frozenset[str]:
        rows = self._db.execute(
            "SELECT entity FROM report_entities WHERE report_id = ?", (report_id,)
        )
        return frozenset(row["entity"] for row in rows)

    def _to_report(self, row: sqlite3.Row) -> Report:
        return Report(
            id=ReportId(row["id"]),
            owner_id=UserId(row["owner_id"]),
            conversation_id=ConversationId(row["conversation_id"]),
            title=row["title"],
            body=row["body"],
            created_at=datetime.fromisoformat(row["created_at"]),
            mentioned_entities=self._entities(row["id"]),
        )


class _Transaction:
    """BEGIN / COMMIT, or ROLLBACK if anything inside fails."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._db = connection

    def __enter__(self) -> None:
        self._db.execute("BEGIN")

    def __exit__(self, kind: type[BaseException] | None, *_: object) -> None:
        self._db.execute("ROLLBACK" if kind else "COMMIT")
