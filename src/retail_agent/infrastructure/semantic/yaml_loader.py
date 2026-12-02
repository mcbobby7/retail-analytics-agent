"""Reads config/semantic/*.yaml and turns it into a domain SemanticModel.

Two layers of checking happen here:
1. Pydantic checks the file's shape (right keys, right types, no typos in keys).
2. The domain objects check the meaning (names are valid, metrics resolve, no loops).

Either way, a broken file stops the agent at startup with a ConfigurationError
that says which file and what's wrong.
"""

import re
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from retail_agent.domain.analytics import (
    ColumnRef,
    Dimension,
    DimensionKind,
    Entity,
    Join,
    Metric,
    MetricKind,
    SemanticModel,
    TimeGrain,
)
from retail_agent.shared.errors import ConfigurationError

# "entity.column" references inside a SQL expression.
_COLUMN_REFERENCE = re.compile(r"\b([a-z_][a-z0-9_]*)\.[a-z_][a-z0-9_]*\b")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _EntityFile(_Strict):
    table: str
    key: str
    description: str = ""


class _DimensionFile(_Strict):
    kind: Literal["categorical", "time"] = "categorical"
    sql: str = ""
    grains: list[TimeGrain] = []
    description: str = ""


class _MetricFile(_Strict):
    sql: str
    description: str = ""
    filter: str = ""
    depends_on: list[str] = []


class _SecurityFile(_Strict):
    scope_dimension: str
    person_key: str


class _SemanticFile(_Strict):
    entities: dict[str, _EntityFile]
    joins: list[Annotated[list[str], Field(min_length=2, max_length=2)]]
    dimensions: dict[str, _DimensionFile | None]
    metrics: dict[str, _MetricFile]
    security: _SecurityFile


def _entities_in(expression: str, known: set[str]) -> frozenset[str]:
    return frozenset(m for m in _COLUMN_REFERENCE.findall(expression) if m in known)


def _to_domain(raw: _SemanticFile) -> SemanticModel:
    entities = {
        name: Entity(name=name, table=e.table, key=e.key, description=e.description)
        for name, e in raw.entities.items()
    }
    joins = tuple(Join.parse(left, right) for left, right in raw.joins)

    dimensions = {}
    for name, d in raw.dimensions.items():
        d = d or _DimensionFile()
        dimensions[name] = Dimension(
            name=name,
            kind=DimensionKind(d.kind),
            sql=d.sql.strip(),
            description=d.description.strip(),
            grains=frozenset(d.grains),
        )

    known = set(entities)
    metrics = {}
    for name, m in raw.metrics.items():
        derived = bool(m.depends_on)
        metrics[name] = Metric(
            name=name,
            sql=m.sql.strip(),
            description=m.description.strip(),
            kind=MetricKind.DERIVED if derived else MetricKind.SIMPLE,
            entities=frozenset() if derived else _entities_in(f"{m.sql} {m.filter}", known),
            filter=m.filter.strip(),
            depends_on=frozenset(m.depends_on),
        )

    return SemanticModel(
        entities=entities,
        joins=joins,
        dimensions=dimensions,
        metrics=metrics,
        scope_dimension=raw.security.scope_dimension,
        person_key=ColumnRef.parse(raw.security.person_key),
    )


def load_semantic_model(path: Path) -> SemanticModel:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigurationError(f"semantic model file not found: {path}") from None
    except yaml.YAMLError as error:
        raise ConfigurationError(f"{path} isn't valid YAML: {error}") from error

    try:
        return _to_domain(_SemanticFile.model_validate(data))
    except ValidationError as error:
        raise ConfigurationError(f"{path} has the wrong structure:\n{error}") from error
    except ValueError as error:
        raise ConfigurationError(f"{path}: {error}") from error
