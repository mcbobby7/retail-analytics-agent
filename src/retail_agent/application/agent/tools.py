"""The three things the agent can do with data.

- ``describe_schema`` tells the model what it can ask for: the metric and
  dimension menu, plus the table columns for custom SQL (PII already removed).
- ``query_metrics`` takes a filled-in spec and runs it through the semantic
  compiler. This is the default path.
- ``run_sql`` takes SQL the model wrote and runs it through the fallback
  validator. Only for questions the menu can't express.

Both query tools end the same way: run with the cost caps, mask the result,
and hand back a ``ToolOutcome``. Nothing unmasked ever leaves this module.

Errors are sorted into what happens next:

- **fixable**: the model made a mistake (unknown metric, bad SQL). The error is
  written for the model so one repair call can fix it.
- **refused**: a policy said no (another brand, PII). Retrying won't help and
  the user gets told why.
- **failed**: BigQuery or something else broke.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date
from enum import StrEnum

from pydantic import ValidationError

from retail_agent.application.agent.schemas import FilterInput, MetricsQueryInput
from retail_agent.application.ports import QueryRunner, SchemaSource, SpecCompiler, SqlValidator
from retail_agent.domain.access import User
from retail_agent.domain.analytics import InvalidQuerySpecError, SemanticModel, SqlQuery
from retail_agent.domain.analytics.semantic import ColumnRef, DimensionKind
from retail_agent.domain.analytics.sql import QueryResult
from retail_agent.domain.privacy import PrivacyPolicy, PseudonymVault, ResultMasker
from retail_agent.shared.errors import (
    AccessDeniedError,
    AgentError,
    PrivacyViolationError,
    QueryRejectedError,
)

# Rows shown to the model per result. The rest is summarised as a count.
MAX_ROWS_FOR_MODEL = 50


class ToolStatus(StrEnum):
    OK = "ok"
    FIXABLE = "fixable"
    REFUSED = "refused"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    tool: str
    status: ToolStatus
    sql: str = ""
    result: QueryResult | None = None
    # What the model sees when something went wrong, so it can fix it.
    error_for_model: str = ""
    # What the person sees when we can't go on.
    user_message: str = ""
    # The dates the numbers cover, like "2026-07-01 to 2026-09-30". Empty if there's no window.
    period: str = ""

    @property
    def ok(self) -> bool:
        return self.status is ToolStatus.OK

    @property
    def is_empty(self) -> bool:
        return self.ok and self.result is not None and self.result.is_empty

    def for_model(self) -> str:
        """A compact, already-masked view of the outcome for the answer prompt."""
        if not self.ok or self.result is None:
            return f"[{self.tool}] {self.status.value}: {self.error_for_model or self.user_message}"
        result = self.result
        shown = result.as_dicts()[:MAX_ROWS_FOR_MODEL]
        lines = [f"[{self.tool}] {result.row_count} row(s), columns: {', '.join(result.columns)}"]
        if self.period:
            lines.append(f"dates covered: {self.period}")
        lines += [json.dumps(row, default=str) for row in shown]
        hidden = result.row_count - len(shown)
        if hidden > 0:
            lines.append(f"... {hidden} more row(s) not shown")
        if result.truncated:
            lines.append("(the result hit the row limit, so there may be more)")
        return "\n".join(lines)


def _from_agent_error(tool: str, status: ToolStatus, sql: str, error: AgentError) -> ToolOutcome:
    return ToolOutcome(
        tool, status, sql, error_for_model=error.detail, user_message=error.user_message
    )


def _outcome_for_error(tool: str, error: Exception, sql: str = "") -> ToolOutcome:
    if isinstance(error, InvalidQuerySpecError | ValidationError):
        return ToolOutcome(tool, ToolStatus.FIXABLE, sql, error_for_model=str(error))
    if isinstance(error, QueryRejectedError):
        return ToolOutcome(
            tool,
            ToolStatus.FIXABLE,
            sql,
            error_for_model=error.detail,
            user_message=error.user_message,
        )
    if isinstance(error, AccessDeniedError | PrivacyViolationError):
        return ToolOutcome(
            tool,
            ToolStatus.REFUSED,
            sql,
            error_for_model=error.detail,
            user_message=error.user_message,
        )
    if isinstance(error, AgentError):
        return ToolOutcome(
            tool,
            ToolStatus.FAILED,
            sql,
            error_for_model=error.detail,
            user_message=error.user_message,
        )
    raise error


class AnalyticsTools:
    def __init__(
        self,
        *,
        model: SemanticModel,
        privacy: PrivacyPolicy,
        compiler: SpecCompiler,
        validator: SqlValidator,
        runner: QueryRunner,
        masker: ResultMasker,
        schema: SchemaSource,
        today: Callable[[], date] = date.today,
    ) -> None:
        self._model = model
        self._privacy = privacy
        self._compiler = compiler
        self._validator = validator
        self._runner = runner
        self._masker = masker
        self._schema = schema
        self._today = today

    # --- describe_schema ---

    def describe_menu(self) -> str:
        lines = ["METRICS (use these names in query_metrics):"]
        for metric in sorted(self._model.metrics.values(), key=lambda m: m.name):
            lines.append(f"- {metric.name}: {metric.description}".rstrip(": "))
        lines.append("")
        lines.append("DIMENSIONS (group or filter by these):")
        for dim in sorted(self._model.dimensions.values(), key=lambda d: d.name):
            note = ""
            if dim.kind is DimensionKind.TIME:
                note = f" [time; grains: {', '.join(sorted(g.value for g in dim.grains))}]"
            elif self._privacy.should_pseudonymize(ColumnRef.parse(dim.name)):
                note = " [customer id; values are pseudonyms like C-1a2b3c4d5e]"
            elif self._privacy.needs_small_group_suppression([ColumnRef.parse(dim.name)]):
                note = " [demographic; small groups are hidden]"
            lines.append(f"- {dim.name}{note}: {dim.description}".rstrip(": "))
        return "\n".join(lines)

    def describe_schema(self) -> str:
        return (
            f"{self.describe_menu()}\n\n"
            "TABLES (only for run_sql, when the menu can't answer the question):\n"
            f"{self._schema.describe()}"
        )

    # --- query_metrics ---

    def query_metrics(
        self, arguments: MetricsQueryInput | dict[str, object], *, user: User, vault: PseudonymVault
    ) -> ToolOutcome:
        tool = "query_metrics"
        try:
            parsed = (
                arguments
                if isinstance(arguments, MetricsQueryInput)
                else MetricsQueryInput.model_validate(arguments)
            )
            parsed = self._reveal_pseudonyms(parsed, vault)
            spec = parsed.to_spec()
            today = self._today()
            query = self._compiler.compile(spec, user=user, today=today)
        except Exception as error:
            return _outcome_for_error(tool, error)
        dates = spec.time.resolve(today) if spec.time else None
        return replace(self._run(tool, query, vault), period=dates.describe() if dates else "")

    def _reveal_pseudonyms(
        self, arguments: MetricsQueryInput, vault: PseudonymVault
    ) -> MetricsQueryInput:
        """Turn pseudonyms in customer-id filters back into the real ids, for follow-ups."""
        filters: list[FilterInput] = []
        for f in arguments.filters:
            if self._privacy.should_pseudonymize(ColumnRef.parse(f.dimension)):
                real: list[str | int | float | bool] = []
                for value in f.values:
                    revealed = vault.reveal(str(value))
                    if revealed is None:
                        raise InvalidQuerySpecError(
                            f"{value!r} isn't a customer from earlier in this conversation. "
                            "Customer filters only accept pseudonyms that came up before."
                        )
                    real.append(revealed)
                f = f.model_copy(update={"values": real})
            filters.append(f)
        return arguments.model_copy(update={"filters": filters})

    # --- run_sql ---

    def run_sql(self, sql: str, *, user: User, vault: PseudonymVault) -> ToolOutcome:
        tool = "run_sql"
        try:
            query = self._validator.validate(sql, user=user)
        except Exception as error:
            return _outcome_for_error(tool, error, sql)
        return self._run(tool, query, vault)

    # --- Shared ---

    def _run(self, tool: str, query: SqlQuery, vault: PseudonymVault) -> ToolOutcome:
        try:
            raw = self._runner.run(query)
        except Exception as error:
            return _outcome_for_error(tool, error, query.sql)
        masked = self._masker.mask(raw, query.columns, vault)
        return ToolOutcome(tool, ToolStatus.OK, query.sql, masked)
