"""What the application layer needs from the outside world, as interfaces.

The agent depends on these and nothing else. BigQuery, the semantic compiler,
the SQL validator and the schema catalog implement them in infrastructure, and
tests swap in fakes. The LLM port lives in ``application.llm``.
"""

from collections.abc import Sequence
from datetime import date, datetime
from typing import Protocol

from retail_agent.domain.access import User, UserId
from retail_agent.domain.analytics import QuerySpec, SqlQuery
from retail_agent.domain.analytics.sql import QueryResult
from retail_agent.domain.knowledge import ScoredTrio
from retail_agent.domain.personalization import Persona
from retail_agent.domain.reports import DeletionRequest, Report, ReportId


class QueryRunner(Protocol):
    def run(self, query: SqlQuery) -> QueryResult: ...


class SpecCompiler(Protocol):
    def compile(self, spec: QuerySpec, *, user: User, today: date) -> SqlQuery: ...


class SqlValidator(Protocol):
    def validate(self, sql: str, *, user: User) -> SqlQuery: ...


class SchemaSource(Protocol):
    def describe(self) -> str: ...


class ReportRepository(Protocol):
    def add(self, report: Report) -> None: ...

    def get(self, report_id: ReportId) -> Report | None: ...

    def list_for_owner(self, owner_id: UserId) -> Sequence[Report]: ...

    def delete_confirmed(self, request: DeletionRequest, *, at: datetime) -> int:
        """Hard-delete the reports in a confirmed request and log it, in one transaction.

        Only deletes reports still owned by whoever made the request. Returns how
        many were actually deleted.
        """
        ...


class TrioRetriever(Protocol):
    """Finds the approved trios most like a question, best first."""

    def similar(self, question: str, k: int = 3) -> list[ScoredTrio]: ...


class PersonaSource(Protocol):
    """The persona in force right now. May change between calls without a restart."""

    def current(self) -> Persona: ...
