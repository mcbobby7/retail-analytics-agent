"""What the application layer needs from the outside world, as interfaces.

The agent depends on these and nothing else. BigQuery, the semantic compiler,
the SQL validator and the schema catalog implement them in infrastructure, and
tests swap in fakes. The LLM port lives in ``application.llm``.
"""

from datetime import date
from typing import Protocol

from retail_agent.domain.access import User
from retail_agent.domain.analytics import QuerySpec, SqlQuery
from retail_agent.domain.analytics.sql import QueryResult


class QueryRunner(Protocol):
    def run(self, query: SqlQuery) -> QueryResult: ...


class SpecCompiler(Protocol):
    def compile(self, spec: QuerySpec, *, user: User, today: date) -> SqlQuery: ...


class SqlValidator(Protocol):
    def validate(self, sql: str, *, user: User) -> SqlQuery: ...


class SchemaSource(Protocol):
    def describe(self) -> str: ...
