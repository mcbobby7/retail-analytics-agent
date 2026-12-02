"""A ready-to-run SQL query: the text, its parameters and what its columns mean.

Both query paths produce one of these. The semantic compiler builds it from a
QuerySpec, and the fallback validator builds it from SQL the model wrote. After
that they're treated the same way: run, masked, then shown to the model.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from retail_agent.domain.analytics.query import FilterValue

ParamType = Literal["STRING", "INT64", "FLOAT64", "BOOL", "TIMESTAMP"]
ColumnKind = Literal["metric", "dimension", "time", "column"]


@dataclass(frozen=True, slots=True)
class QueryParameter:
    name: str
    type: ParamType
    value: FilterValue | datetime | tuple[FilterValue, ...]
    is_array: bool = False


@dataclass(frozen=True, slots=True)
class OutputColumn:
    """A column in the result, and where it came from (needed for masking)."""

    name: str
    source: str
    kind: ColumnKind
    # True for customer ids: the value must be swapped for a pseudonym before use.
    pseudonymize: bool = False


@dataclass(frozen=True, slots=True)
class SqlQuery:
    sql: str
    parameters: tuple[QueryParameter, ...] = ()
    columns: tuple[OutputColumn, ...] = ()


# Plain values only, so results are easy to mask, log and hand to the model.
CellValue = str | int | float | bool | None


@dataclass(frozen=True, slots=True)
class QueryResult:
    columns: tuple[str, ...]
    rows: tuple[tuple[CellValue, ...], ...]
    bytes_processed: int = 0
    # True when there were more rows than the row cap and the rest were dropped.
    truncated: bool = False
    job_id: str = ""

    def __post_init__(self) -> None:
        width = len(self.columns)
        if any(len(row) != width for row in self.rows):
            raise ValueError("Every row must have one value per column.")

    @property
    def row_count(self) -> int:
        return len(self.rows)

    @property
    def is_empty(self) -> bool:
        return not self.rows

    def as_dicts(self) -> list[dict[str, CellValue]]:
        return [dict(zip(self.columns, row, strict=True)) for row in self.rows]
