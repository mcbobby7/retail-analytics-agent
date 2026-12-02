"""Analytics context: the semantic layer and turning questions into safe queries."""

from retail_agent.domain.analytics.joins import JoinStep, plan_joins
from retail_agent.domain.analytics.model import SemanticModel
from retail_agent.domain.analytics.query import (
    DateRange,
    Filter,
    FilterOp,
    InvalidQuerySpecError,
    OrderBy,
    QuerySpec,
    RelativeRange,
    TimeWindow,
)
from retail_agent.domain.analytics.semantic import (
    ColumnRef,
    Dimension,
    DimensionKind,
    Entity,
    Join,
    Metric,
    MetricKind,
    TimeGrain,
)
from retail_agent.domain.analytics.sql import OutputColumn, QueryParameter, SqlQuery

__all__ = [
    "ColumnRef",
    "DateRange",
    "Dimension",
    "DimensionKind",
    "Entity",
    "Filter",
    "FilterOp",
    "InvalidQuerySpecError",
    "Join",
    "JoinStep",
    "Metric",
    "MetricKind",
    "OrderBy",
    "OutputColumn",
    "QueryParameter",
    "QuerySpec",
    "RelativeRange",
    "SemanticModel",
    "SqlQuery",
    "TimeGrain",
    "TimeWindow",
    "plan_joins",
]
