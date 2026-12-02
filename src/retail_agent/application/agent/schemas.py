"""The shapes the model fills in, as pydantic models.

These get sent to Gemini as JSON schemas, so the model's reply is checked for
shape before we look at it. They're deliberately plain (strings, lists, simple
enums) since that's what models fill in most reliably. Turning them into
domain objects is where the real checks happen.
"""

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from retail_agent.domain.analytics import (
    DateRange,
    Filter,
    FilterOp,
    InvalidQuerySpecError,
    OrderBy,
    QuerySpec,
    RelativeRange,
    TimeGrain,
    TimeWindow,
)
from retail_agent.domain.analytics.query import DEFAULT_LIMIT, FilterValue

FilterOpName = Literal["eq", "neq", "in", "not_in", "gt", "gte", "lt", "lte"]
GrainName = Literal["day", "week", "month", "quarter", "year"]
RangeName = Literal[
    "last_7_days",
    "last_30_days",
    "last_90_days",
    "last_month",
    "last_quarter",
    "last_year",
    "month_to_date",
    "quarter_to_date",
    "year_to_date",
    "all_time",
]


class FilterInput(BaseModel):
    dimension: str = Field(description="Dimension name, e.g. products.brand")
    op: FilterOpName
    values: list[str | int | float | bool] = Field(min_length=1)


class TimeInput(BaseModel):
    dimension: str = Field(description="A time dimension, e.g. order_items.created_at")
    grain: GrainName | None = Field(default=None, description="Break results down by this")
    range: RangeName | None = Field(default=None, description="A named range")
    start: date | None = Field(default=None, description="Custom range start (inclusive)")
    end: date | None = Field(default=None, description="Custom range end (exclusive)")


class SortInput(BaseModel):
    field: str
    descending: bool = True


class MetricsQueryInput(BaseModel):
    """Arguments for query_metrics."""

    metrics: list[str] = Field(min_length=1)
    dimensions: list[str] = Field(default_factory=list)
    filters: list[FilterInput] = Field(default_factory=list)
    time: TimeInput | None = None
    order_by: list[SortInput] = Field(default_factory=list)
    limit: int = DEFAULT_LIMIT

    def to_spec(self) -> QuerySpec:
        """Build the domain spec. Raises InvalidQuerySpecError with a fixable message."""
        return QuerySpec(
            metrics=tuple(self.metrics),
            dimensions=tuple(self.dimensions),
            filters=tuple(
                Filter(f.dimension, FilterOp(f.op), tuple[FilterValue, ...](f.values))
                for f in self.filters
            ),
            time=self._time_window(),
            order_by=tuple(OrderBy(s.field, s.descending) for s in self.order_by),
            limit=self.limit,
        )

    def _time_window(self) -> TimeWindow | None:
        t = self.time
        if t is None:
            return None
        grain = TimeGrain(t.grain) if t.grain else None
        if t.start or t.end:
            if not (t.start and t.end):
                raise InvalidQuerySpecError("A custom date range needs both start and end.")
            if t.range:
                raise InvalidQuerySpecError("Use either a named range or start/end, not both.")
            return TimeWindow(t.dimension, grain, DateRange(t.start, t.end))
        return TimeWindow(t.dimension, grain, RelativeRange(t.range or "all_time"))


# --- The plan ---

Intent = Literal["analysis", "clarify", "out_of_scope", "chat"]
MAX_STEPS = 3


class QueryStep(BaseModel):
    tool: Literal["query_metrics", "run_sql"]
    purpose: str = Field(description="One short line on what this query is for")
    metrics_query: MetricsQueryInput | None = Field(
        default=None, description="Required when tool is query_metrics"
    )
    sql: str | None = Field(default=None, description="Required when tool is run_sql")


class Plan(BaseModel):
    """What the planner decides to do with a question."""

    intent: Intent = Field(
        description=(
            "analysis: needs data. clarify: too vague to answer, ask one question. "
            "out_of_scope: not about this business's data. chat: greetings and thanks."
        )
    )
    reply: str = Field(
        default="", description="What to say for clarify, out_of_scope or chat. Empty otherwise."
    )
    steps: list[QueryStep] = Field(default_factory=list, max_length=MAX_STEPS)


class Repair(BaseModel):
    """The repair step's reply: a corrected step, or a reason to stop trying."""

    give_up: bool = Field(
        default=False,
        description=(
            "true if the step can't be fixed, or if an empty result is genuinely correct "
            "(for example no sales in that period)"
        ),
    )
    reason: str = Field(default="", description="One short line on what was wrong")
    step: QueryStep | None = Field(default=None, description="The corrected step")
