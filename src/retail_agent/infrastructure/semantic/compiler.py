"""Turns a QuerySpec (the model's "order slip") into BigQuery SQL.

How the pieces are built:

- **Metrics** come from the YAML. If a metric has a filter, it's applied inside
  the aggregate (``SUM(IF(<filter>, sale_price, NULL))``) rather than in WHERE,
  so revenue and cancelled_items can sit in the same query without one filter
  messing up the other. Derived metrics have their building blocks substituted in.
- **Dimensions** come from the YAML too, either a plain column or an expression.
- **Joins** come from the join plan, never from the model.
- **Filter values and dates** are passed as query parameters (``@p0``), never
  pasted into the SQL text. That's what makes injection through a filter value
  impossible.

The final SQL is parsed back with sqlglot, which both formats it and proves
it's syntactically valid before it goes anywhere near BigQuery.
"""

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Literal

import sqlglot
from sqlglot import exp

from retail_agent.domain.analytics import (
    ColumnRef,
    Filter,
    FilterOp,
    InvalidQuerySpecError,
    Metric,
    MetricKind,
    QuerySpec,
    SemanticModel,
    TimeGrain,
)
from retail_agent.domain.analytics.query import FilterValue

DIALECT = "bigquery"

ParamType = Literal["STRING", "INT64", "FLOAT64", "BOOL", "TIMESTAMP"]

_DATASET = re.compile(r"^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*$")

_GRAIN_SQL = {
    TimeGrain.DAY: "DAY",
    TimeGrain.WEEK: "ISOWEEK",
    TimeGrain.MONTH: "MONTH",
    TimeGrain.QUARTER: "QUARTER",
    TimeGrain.YEAR: "YEAR",
}

_OPERATORS = {
    FilterOp.EQ: "=",
    FilterOp.NEQ: "!=",
    FilterOp.GT: ">",
    FilterOp.GTE: ">=",
    FilterOp.LT: "<",
    FilterOp.LTE: "<=",
}


@dataclass(frozen=True, slots=True)
class QueryParameter:
    name: str
    type: ParamType
    value: FilterValue | datetime | tuple[FilterValue, ...]
    is_array: bool = False


@dataclass(frozen=True, slots=True)
class OutputColumn:
    """A column in the result, and where it came from (needed later for masking)."""

    name: str
    source: str
    kind: Literal["metric", "dimension", "time"]


@dataclass(frozen=True, slots=True)
class CompiledQuery:
    sql: str
    parameters: tuple[QueryParameter, ...]
    columns: tuple[OutputColumn, ...]


def _parse(sql: str) -> exp.Expr:
    return sqlglot.parse_one(sql, read=DIALECT)


def _render(expression: exp.Expr) -> str:
    return expression.sql(dialect=DIALECT)


def _param_type(values: tuple[FilterValue, ...], where: str) -> ParamType:
    # bool has to be checked before int, because True is an int in Python.
    if all(isinstance(v, bool) for v in values):
        return "BOOL"
    if any(isinstance(v, bool) for v in values):
        raise InvalidQuerySpecError(f"Filter on {where!r} mixes true/false with other values.")
    if all(isinstance(v, int) for v in values):
        return "INT64"
    if all(isinstance(v, int | float) for v in values):
        return "FLOAT64"
    if all(isinstance(v, str) for v in values):
        return "STRING"
    raise InvalidQuerySpecError(f"Filter on {where!r} mixes text and numbers.")


def _midnight(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


class SemanticCompiler:
    def __init__(self, model: SemanticModel, dataset: str) -> None:
        if not _DATASET.match(dataset):
            raise ValueError(f"{dataset!r} doesn't look like a BigQuery dataset name.")
        self._model = model
        self._dataset = dataset
        self._metric_cache: dict[str, exp.Expr] = {}

    # --- Metrics ---

    def _metric_expression(self, metric: Metric) -> exp.Expr:
        if metric.name not in self._metric_cache:
            if metric.kind is MetricKind.SIMPLE:
                built = self._simple_metric(metric)
            else:
                built = self._derived_metric(metric)
            self._metric_cache[metric.name] = built
        return self._metric_cache[metric.name].copy()

    @staticmethod
    def _simple_metric(metric: Metric) -> exp.Expr:
        expression = _parse(metric.sql)
        if not metric.filter:
            return expression
        condition = _parse(metric.filter)
        for aggregate in list(expression.find_all(exp.AggFunc)):
            argument = aggregate.this
            if isinstance(argument, exp.Star):
                aggregate.set("this", exp.If(this=condition.copy(), true=exp.Literal.number(1)))
            elif isinstance(argument, exp.Distinct):
                argument.set(
                    "expressions",
                    [exp.If(this=condition.copy(), true=e) for e in argument.expressions],
                )
            else:
                aggregate.set("this", exp.If(this=condition.copy(), true=argument))
        return expression

    def _derived_metric(self, metric: Metric) -> exp.Expr:
        def substitute(node: exp.Expr) -> exp.Expr:
            if isinstance(node, exp.Column) and not node.table and node.name in metric.depends_on:
                return exp.Paren(this=self._metric_expression(self._model.metric(node.name)))
            return node

        return _parse(metric.sql).transform(substitute)

    # --- Dimensions ---

    def _dimension_expression(self, name: str) -> exp.Expr:
        return _parse(self._model.dimension(name).expression)

    @staticmethod
    def _aliases(names: tuple[str, ...]) -> dict[str, str]:
        """Short column names (category, state...) unless two would clash."""
        columns = [ColumnRef.parse(n).column for n in names]
        return {
            name: column if columns.count(column) == 1 else name.replace(".", "_")
            for name, column in zip(names, columns, strict=True)
        }

    # --- Compile ---

    def compile(self, spec: QuerySpec, *, today: date) -> CompiledQuery:
        self._model.validate(spec)
        root, joins = self._model.join_plan(spec)

        parameters: list[QueryParameter] = []
        select: list[str] = []
        columns: list[OutputColumn] = []
        group_by: list[str] = []
        alias_for: dict[str, str] = {}

        for name, alias in self._aliases(spec.dimensions).items():
            select.append(f"{_render(self._dimension_expression(name))} AS {alias}")
            columns.append(OutputColumn(alias, name, "dimension"))
            group_by.append(alias)
            alias_for[name] = alias

        if spec.time and spec.time.grain:
            alias = str(spec.time.grain)
            truncated = (
                f"DATE_TRUNC(DATE({_render(self._dimension_expression(spec.time.dimension))}), "
                f"{_GRAIN_SQL[spec.time.grain]})"
            )
            select.append(f"{truncated} AS {alias}")
            columns.append(OutputColumn(alias, spec.time.dimension, "time"))
            group_by.append(alias)
            alias_for[spec.time.dimension] = alias

        for name in spec.metrics:
            rendered = _render(self._metric_expression(self._model.metric(name)))
            select.append(f"{rendered} AS {name}")
            columns.append(OutputColumn(name, name, "metric"))
            alias_for[name] = name

        where = [self._filter(f, parameters) for f in spec.filters]
        if spec.time and (window := spec.time.resolve(today)):
            column = _render(self._dimension_expression(spec.time.dimension))
            parameters.append(QueryParameter("time_start", "TIMESTAMP", _midnight(window.start)))
            parameters.append(QueryParameter("time_end", "TIMESTAMP", _midnight(window.end)))
            where.append(f"{column} >= @time_start AND {column} < @time_end")

        sql = [f"SELECT {', '.join(select)}", f"FROM {self._table(root)} AS {root}"]
        for step in joins:
            sql.append(
                f"LEFT JOIN {self._table(step.entity)} AS {step.entity} "
                f"ON {step.join.left} = {step.join.right}"
            )
        if where:
            sql.append("WHERE " + " AND ".join(f"({w})" for w in where))
        if group_by:
            sql.append("GROUP BY " + ", ".join(group_by))
        sql.append("ORDER BY " + self._order_by(spec, alias_for))
        sql.append(f"LIMIT {spec.limit}")

        formatted = _parse("\n".join(sql)).sql(dialect=DIALECT, pretty=True)
        return CompiledQuery(formatted, tuple(parameters), tuple(columns))

    def _table(self, entity: str) -> str:
        return f"`{self._dataset}.{self._model.entities[entity].table}`"

    def _filter(self, f: Filter, parameters: list[QueryParameter]) -> str:
        column = _render(self._dimension_expression(f.dimension))
        name = f"p{len(parameters)}"
        param_type = _param_type(f.values, f.dimension)
        if f.op.takes_many_values:
            parameters.append(QueryParameter(name, param_type, f.values, is_array=True))
            negate = "NOT " if f.op is FilterOp.NOT_IN else ""
            return f"{column} {negate}IN UNNEST(@{name})"
        parameters.append(QueryParameter(name, param_type, f.values[0]))
        return f"{column} {_OPERATORS[f.op]} @{name}"

    @staticmethod
    def _order_by(spec: QuerySpec, alias_for: dict[str, str]) -> str:
        if spec.order_by:
            return ", ".join(
                f"{alias_for[o.field]} {'DESC' if o.descending else 'ASC'}" for o in spec.order_by
            )
        # Sensible defaults: time series in date order, everything else biggest first.
        if spec.time and spec.time.grain:
            return f"{alias_for[spec.time.dimension]} ASC"
        return f"{spec.metrics[0]} DESC"
