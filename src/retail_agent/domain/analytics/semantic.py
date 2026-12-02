"""The building blocks of the semantic layer: the "menu" the model orders from.

- An **Entity** is a table we can query, like ``order_items``.
- A **Join** says how two entities connect, like ``order_items.product_id = products.id``.
- A **Dimension** is something you can group or filter by, like ``products.category``.
- A **Metric** is a number you can ask for, like ``revenue``.

These are definitions only. They hold no data, and they don't know anything
about YAML or BigQuery. Loading them from config and turning them into SQL
happens elsewhere.
"""

import re
from dataclasses import dataclass, field
from enum import StrEnum

_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*$")


def _check_identifier(value: str, what: str) -> None:
    if not _IDENTIFIER.match(value):
        raise ValueError(
            f"{what} {value!r} should be lowercase letters, digits and underscores only."
        )


@dataclass(frozen=True, slots=True)
class ColumnRef:
    """A column on an entity, written as ``entity.column``."""

    entity: str
    column: str

    def __post_init__(self) -> None:
        _check_identifier(self.entity, "Entity name")
        _check_identifier(self.column, "Column name")

    @classmethod
    def parse(cls, text: str) -> "ColumnRef":
        entity, dot, column = text.strip().partition(".")
        if not dot:
            raise ValueError(f"Expected 'entity.column', got {text!r}.")
        return cls(entity, column)

    def __str__(self) -> str:
        return f"{self.entity}.{self.column}"


@dataclass(frozen=True, slots=True)
class Entity:
    name: str
    table: str
    key: str
    description: str = ""

    def __post_init__(self) -> None:
        _check_identifier(self.name, "Entity name")
        _check_identifier(self.table, "Table name")
        _check_identifier(self.key, "Key column")


@dataclass(frozen=True, slots=True)
class Join:
    """An equality join between two entities. Direction doesn't matter."""

    left: ColumnRef
    right: ColumnRef

    def __post_init__(self) -> None:
        if self.left.entity == self.right.entity:
            raise ValueError(f"A join needs two different entities, got {self.left.entity!r}.")

    @classmethod
    def parse(cls, left: str, right: str) -> "Join":
        return cls(ColumnRef.parse(left), ColumnRef.parse(right))

    @property
    def entities(self) -> frozenset[str]:
        return frozenset({self.left.entity, self.right.entity})

    def connects(self, a: str, b: str) -> bool:
        return self.entities == {a, b}

    def other_side(self, entity: str) -> str:
        if entity == self.left.entity:
            return self.right.entity
        if entity == self.right.entity:
            return self.left.entity
        raise ValueError(f"{entity!r} isn't part of this join.")


class TimeGrain(StrEnum):
    DAY = "day"
    WEEK = "week"
    MONTH = "month"
    QUARTER = "quarter"
    YEAR = "year"


class DimensionKind(StrEnum):
    CATEGORICAL = "categorical"
    TIME = "time"


@dataclass(frozen=True, slots=True)
class Dimension:
    """Something to group or filter by.

    ``name`` is always ``entity.column`` so it's obvious where it comes from.
    ``sql`` defaults to that column, but can be an expression, like bucketing
    ages into groups.
    """

    name: str
    kind: DimensionKind = DimensionKind.CATEGORICAL
    sql: str = ""
    description: str = ""
    grains: frozenset[TimeGrain] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        ColumnRef.parse(self.name)  # validates the "entity.column" shape
        if self.kind is DimensionKind.TIME and not self.grains:
            raise ValueError(f"Time dimension {self.name!r} needs at least one time grain.")
        if self.kind is DimensionKind.CATEGORICAL and self.grains:
            raise ValueError(f"Only time dimensions can have grains ({self.name!r}).")

    @property
    def entity(self) -> str:
        return ColumnRef.parse(self.name).entity

    @property
    def expression(self) -> str:
        return self.sql or self.name

    def supports(self, grain: TimeGrain) -> bool:
        return grain in self.grains


class MetricKind(StrEnum):
    # An aggregate over columns, e.g. SUM(order_items.sale_price).
    SIMPLE = "simple"
    # Built from other metrics, e.g. revenue / orders_count.
    DERIVED = "derived"


@dataclass(frozen=True, slots=True)
class Metric:
    """A number executives can ask for.

    ``entities`` lists every entity the expression touches, so the compiler knows
    which joins it needs. ``filter`` is a condition that is always part of the
    metric's meaning, like leaving out cancelled and returned items from revenue.
    """

    name: str
    sql: str
    description: str = ""
    kind: MetricKind = MetricKind.SIMPLE
    entities: frozenset[str] = field(default_factory=frozenset)
    filter: str = ""
    depends_on: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        _check_identifier(self.name, "Metric name")
        if not self.sql.strip():
            raise ValueError(f"Metric {self.name!r} needs a SQL expression.")

        if self.kind is MetricKind.SIMPLE:
            if not self.entities:
                raise ValueError(f"Metric {self.name!r} must say which entities it uses.")
            if self.depends_on:
                raise ValueError(
                    f"Simple metric {self.name!r} can't depend on other metrics; "
                    "make it a derived metric instead."
                )
        else:
            if not self.depends_on:
                raise ValueError(f"Derived metric {self.name!r} must list the metrics it uses.")
            if self.name in self.depends_on:
                raise ValueError(f"Metric {self.name!r} can't depend on itself.")
            if self.filter:
                raise ValueError(
                    f"Derived metric {self.name!r} can't have its own filter; "
                    "put filters on the metrics it's built from."
                )
