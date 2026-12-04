"""QuerySpec: the "order slip" the model fills in instead of writing SQL.

The model picks metrics and dimensions by name, adds filters, a time window,
sorting and a limit. This module only checks that the slip makes sense on its
own (no duplicates, sorting by something that's actually selected, sane sizes).
Whether the names exist on the menu is checked later against the semantic model.

Filter values are kept as plain data and never pasted into SQL text; the
compiler turns them into query parameters.
"""

import re
from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum

from retail_agent.domain.analytics.semantic import ColumnRef, TimeGrain

MAX_METRICS = 10
MAX_DIMENSIONS = 5
MAX_FILTERS = 10
MAX_FILTER_VALUES = 100
MAX_LIMIT = 1000
DEFAULT_LIMIT = 100

FilterValue = str | int | float | bool

_METRIC_NAME = re.compile(r"^[a-z_][a-z0-9_]*$")


class InvalidQuerySpecError(ValueError):
    """The spec doesn't make sense. The message is written so the model can fix it."""


def _fail(message: str) -> None:
    raise InvalidQuerySpecError(message)


def _check_dimension_name(name: str) -> None:
    try:
        ColumnRef.parse(name)
    except ValueError:
        _fail(f"Dimension {name!r} should look like 'entity.column', e.g. 'products.category'.")


def _check_no_duplicates(items: tuple[str, ...], what: str) -> None:
    seen: set[str] = set()
    for item in items:
        if item in seen:
            _fail(f"{what} {item!r} is listed more than once.")
        seen.add(item)


# --- Filters ---


class FilterOp(StrEnum):
    EQ = "eq"
    NEQ = "neq"
    IN = "in"
    NOT_IN = "not_in"
    GT = "gt"
    GTE = "gte"
    LT = "lt"
    LTE = "lte"

    @property
    def takes_many_values(self) -> bool:
        return self in (FilterOp.IN, FilterOp.NOT_IN)


@dataclass(frozen=True, slots=True)
class Filter:
    dimension: str
    op: FilterOp
    values: tuple[FilterValue, ...]

    def __post_init__(self) -> None:
        _check_dimension_name(self.dimension)
        if not self.values:
            _fail(f"Filter on {self.dimension!r} needs at least one value.")
        if self.op.takes_many_values:
            if len(self.values) > MAX_FILTER_VALUES:
                _fail(f"Filter on {self.dimension!r} has more than {MAX_FILTER_VALUES} values.")
        elif len(self.values) != 1:
            _fail(f"Filter '{self.op}' on {self.dimension!r} takes exactly one value.")


# --- Time ---


@dataclass(frozen=True, slots=True)
class DateRange:
    """A date range where ``start`` is included and ``end`` is not."""

    start: date
    end: date

    def __post_init__(self) -> None:
        if self.start >= self.end:
            _fail(f"Date range start {self.start} must be before end {self.end}.")

    def describe(self) -> str:
        """The first and last day, both included, the way people say it."""
        return f"{self.start} to {self.end - timedelta(days=1)}"

    def first_days(self, count: int) -> "DateRange":
        """The first ``count`` days, or the whole range if it's shorter than that."""
        return DateRange(self.start, min(self.start + timedelta(days=count), self.end))


def _quarter_start(day: date) -> date:
    return date(day.year, 3 * ((day.month - 1) // 3) + 1, 1)


def _previous_quarter_start(quarter_start: date) -> date:
    month = quarter_start.month - 3
    return (
        date(quarter_start.year - 1, month + 12, 1)
        if month < 1
        else date(quarter_start.year, month, 1)
    )


class RelativeRange(StrEnum):
    """Ranges people say out loud. Resolved against "today" when the query is built."""

    LAST_7_DAYS = "last_7_days"
    LAST_30_DAYS = "last_30_days"
    LAST_90_DAYS = "last_90_days"
    LAST_MONTH = "last_month"
    LAST_QUARTER = "last_quarter"
    LAST_YEAR = "last_year"
    MONTH_TO_DATE = "month_to_date"
    QUARTER_TO_DATE = "quarter_to_date"
    YEAR_TO_DATE = "year_to_date"
    ALL_TIME = "all_time"

    def resolve(self, today: date) -> DateRange | None:
        """Turn the range into actual dates. ``None`` means no date filter at all."""
        tomorrow = today + timedelta(days=1)
        month_start = today.replace(day=1)
        quarter_start = _quarter_start(today)

        match self:
            case RelativeRange.LAST_7_DAYS:
                return DateRange(today - timedelta(days=6), tomorrow)
            case RelativeRange.LAST_30_DAYS:
                return DateRange(today - timedelta(days=29), tomorrow)
            case RelativeRange.LAST_90_DAYS:
                return DateRange(today - timedelta(days=89), tomorrow)
            case RelativeRange.LAST_MONTH:
                previous_month_start = (month_start - timedelta(days=1)).replace(day=1)
                return DateRange(previous_month_start, month_start)
            case RelativeRange.LAST_QUARTER:
                return DateRange(_previous_quarter_start(quarter_start), quarter_start)
            case RelativeRange.LAST_YEAR:
                return DateRange(date(today.year - 1, 1, 1), date(today.year, 1, 1))
            case RelativeRange.MONTH_TO_DATE:
                return DateRange(month_start, tomorrow)
            case RelativeRange.QUARTER_TO_DATE:
                return DateRange(quarter_start, tomorrow)
            case RelativeRange.YEAR_TO_DATE:
                return DateRange(date(today.year, 1, 1), tomorrow)
            case RelativeRange.ALL_TIME:
                return None


@dataclass(frozen=True, slots=True)
class TimeWindow:
    """Which date column to use, an optional breakdown (by month etc.) and a range."""

    dimension: str
    grain: TimeGrain | None = None
    range: RelativeRange | DateRange = RelativeRange.ALL_TIME

    def __post_init__(self) -> None:
        _check_dimension_name(self.dimension)

    def resolve(self, today: date) -> DateRange | None:
        if isinstance(self.range, DateRange):
            return self.range
        return self.range.resolve(today)


# --- Sorting ---


@dataclass(frozen=True, slots=True)
class OrderBy:
    field: str
    descending: bool = True


# --- The spec itself ---


@dataclass(frozen=True, slots=True)
class QuerySpec:
    metrics: tuple[str, ...]
    dimensions: tuple[str, ...] = ()
    filters: tuple[Filter, ...] = ()
    time: TimeWindow | None = None
    order_by: tuple[OrderBy, ...] = ()
    limit: int = DEFAULT_LIMIT

    def __post_init__(self) -> None:
        self._check_metrics()
        self._check_dimensions()
        if len(self.filters) > MAX_FILTERS:
            _fail(f"Use at most {MAX_FILTERS} filters.")
        if not 1 <= self.limit <= MAX_LIMIT:
            _fail(f"Limit must be between 1 and {MAX_LIMIT}, got {self.limit}.")
        self._check_order_by()

    def _check_metrics(self) -> None:
        if not self.metrics:
            _fail("Ask for at least one metric.")
        if len(self.metrics) > MAX_METRICS:
            _fail(f"Ask for at most {MAX_METRICS} metrics at once.")
        for name in self.metrics:
            if not _METRIC_NAME.match(name):
                _fail(f"Metric {name!r} isn't a valid metric name.")
        _check_no_duplicates(self.metrics, "Metric")

    def _check_dimensions(self) -> None:
        if len(self.dimensions) > MAX_DIMENSIONS:
            _fail(f"Group by at most {MAX_DIMENSIONS} dimensions at once.")
        for name in self.dimensions:
            _check_dimension_name(name)
        _check_no_duplicates(self.dimensions, "Dimension")
        if self.time and self.time.dimension in self.dimensions:
            _fail(
                f"{self.time.dimension!r} is the time dimension; use the time grain to "
                "break results down by date instead of listing it as a dimension."
            )

    def _check_order_by(self) -> None:
        _check_no_duplicates(tuple(o.field for o in self.order_by), "Sort field")
        for order in self.order_by:
            if order.field not in self.outputs:
                _fail(
                    f"Can't sort by {order.field!r} because it isn't selected. "
                    f"Pick one of: {', '.join(sorted(self.outputs))}."
                )

    @property
    def outputs(self) -> frozenset[str]:
        """Every column the result will have."""
        names = set(self.metrics) | set(self.dimensions)
        if self.time and self.time.grain:
            names.add(self.time.dimension)
        return frozenset(names)

    @property
    def referenced_dimensions(self) -> frozenset[str]:
        """Every dimension the query touches: grouped, filtered or used for time."""
        names = set(self.dimensions) | {f.dimension for f in self.filters}
        if self.time:
            names.add(self.time.dimension)
        return frozenset(names)
