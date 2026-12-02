"""SemanticModel: the whole menu in one place, checked for consistency.

It's built once at startup from config. If anything doesn't add up (a metric
using a table that doesn't exist, two metrics depending on each other, a
missing scope dimension) it fails right away instead of halfway through a
conversation.

It also answers the questions the compiler and the agent need:
- does this metric / dimension exist? (with "did you mean...?" suggestions)
- is this QuerySpec valid against the menu?
- which tables does a query need?
"""

import difflib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from retail_agent.domain.analytics.joins import JoinStep, UnreachableEntityError, plan_joins
from retail_agent.domain.analytics.query import InvalidQuerySpecError, QuerySpec
from retail_agent.domain.analytics.semantic import (
    ColumnRef,
    Dimension,
    DimensionKind,
    Entity,
    Join,
    Metric,
    MetricKind,
)


def _did_you_mean(name: str, options: Iterable[str]) -> str:
    close = difflib.get_close_matches(name, list(options), n=3, cutoff=0.5)
    return f" Did you mean: {', '.join(close)}?" if close else ""


@dataclass(frozen=True, eq=False)
class SemanticModel:
    entities: Mapping[str, Entity]
    joins: tuple[Join, ...]
    dimensions: Mapping[str, Dimension]
    metrics: Mapping[str, Metric]
    scope_dimension: str
    person_key: ColumnRef
    _base_metrics: dict[str, tuple[Metric, ...]] = field(
        init=False, repr=False, default_factory=dict
    )

    def __post_init__(self) -> None:
        self._check_references()
        self._check_derived_metrics()

    # --- Consistency checks, run once at startup ---

    def _require_entity(self, name: str, used_by: str) -> None:
        if name not in self.entities:
            raise ValueError(f"{used_by} uses unknown entity {name!r}.")

    def _check_references(self) -> None:
        for join in self.joins:
            for entity in join.entities:
                self._require_entity(entity, f"Join {join.left} = {join.right}")
        for dimension in self.dimensions.values():
            self._require_entity(dimension.entity, f"Dimension {dimension.name!r}")
        for metric in self.metrics.values():
            for entity in metric.entities:
                self._require_entity(entity, f"Metric {metric.name!r}")
        if self.scope_dimension not in self.dimensions:
            raise ValueError(f"Scope dimension {self.scope_dimension!r} isn't a dimension.")
        self._require_entity(self.person_key.entity, "The person key")

    def _check_derived_metrics(self) -> None:
        for metric in self.metrics.values():
            for dependency in metric.depends_on:
                if dependency not in self.metrics:
                    raise ValueError(
                        f"Metric {metric.name!r} depends on unknown metric {dependency!r}."
                    )
        for name in self.metrics:
            self._resolve_base_metrics(name, trail=())

    def _resolve_base_metrics(self, name: str, trail: tuple[str, ...]) -> tuple[Metric, ...]:
        if name in trail:
            cycle = " -> ".join((*trail, name))
            raise ValueError(f"Metrics depend on each other in a loop: {cycle}.")
        if name in self._base_metrics:
            return self._base_metrics[name]

        metric = self.metrics[name]
        if metric.kind is MetricKind.SIMPLE:
            resolved: tuple[Metric, ...] = (metric,)
        else:
            seen: dict[str, Metric] = {}
            for dependency in sorted(metric.depends_on):
                for base in self._resolve_base_metrics(dependency, (*trail, name)):
                    seen.setdefault(base.name, base)
            resolved = tuple(seen.values())
        self._base_metrics[name] = resolved
        return resolved

    # --- Lookups ---

    def metric(self, name: str) -> Metric:
        try:
            return self.metrics[name]
        except KeyError:
            raise InvalidQuerySpecError(
                f"There's no metric called {name!r}.{_did_you_mean(name, self.metrics)}"
            ) from None

    def dimension(self, name: str) -> Dimension:
        try:
            return self.dimensions[name]
        except KeyError:
            raise InvalidQuerySpecError(
                f"There's no dimension called {name!r}.{_did_you_mean(name, self.dimensions)}"
            ) from None

    def base_metrics(self, name: str) -> tuple[Metric, ...]:
        """The simple metrics a metric is ultimately built from (itself, if it's simple)."""
        self.metric(name)
        return self._base_metrics[name]

    def metric_entities(self, name: str) -> frozenset[str]:
        return frozenset(e for base in self.base_metrics(name) for e in base.entities)

    # --- Checking a spec against the menu ---

    def validate(self, spec: QuerySpec) -> None:
        """Raise InvalidQuerySpecError if the spec asks for anything not on the menu."""
        for name in spec.metrics:
            self.metric(name)
        for name in (*spec.dimensions, *(f.dimension for f in spec.filters)):
            dimension = self.dimension(name)
            if dimension.kind is DimensionKind.TIME and name in spec.dimensions:
                raise InvalidQuerySpecError(
                    f"{name!r} is a date. Use the time window with a grain "
                    "(day, week, month...) to break results down by date."
                )
        if spec.time:
            dimension = self.dimension(spec.time.dimension)
            if dimension.kind is not DimensionKind.TIME:
                raise InvalidQuerySpecError(
                    f"{dimension.name!r} isn't a date, so it can't be used as the time window."
                )
            if spec.time.grain and not dimension.supports(spec.time.grain):
                grains = ", ".join(sorted(dimension.grains))
                raise InvalidQuerySpecError(
                    f"{dimension.name!r} can't be broken down by {spec.time.grain}. "
                    f"Pick one of: {grains}."
                )

    def entities_for(self, spec: QuerySpec) -> frozenset[str]:
        """Every table the query needs, before access rules add anything."""
        needed: set[str] = set()
        for name in spec.metrics:
            needed |= self.metric_entities(name)
        for name in spec.referenced_dimensions:
            needed.add(self.dimension(name).entity)
        return frozenset(needed)

    # --- Joins ---

    def root_entity(self, spec: QuerySpec) -> str:
        """The table the query starts from.

        It has to be a table every requested metric is computed on, otherwise
        joining one metric's table onto another's would multiply rows and
        inflate the numbers. If there's more than one candidate, the best
        connected one wins (the fact table everything else hangs off).
        """
        candidates: set[str] | None = None
        for name in spec.metrics:
            for base in self.base_metrics(name):
                candidates = (
                    set(base.entities) if candidates is None else candidates & base.entities
                )
        if not candidates:
            raise InvalidQuerySpecError(
                f"The metrics {', '.join(spec.metrics)} come from different tables and can't "
                "be combined in one query. Ask for them in separate queries."
            )

        def connections(entity: str) -> int:
            return sum(1 for join in self.joins if entity in join.entities)

        return max(sorted(candidates), key=connections)

    def join_plan(
        self, spec: QuerySpec, *, also_needs: Iterable[str] = ()
    ) -> tuple[str, tuple[JoinStep, ...]]:
        """The starting table and the joins needed to reach everything the query uses.

        ``also_needs`` lets the compiler pull in tables for its own rules, like
        the brand table for a manager's access filter.
        """
        root = self.root_entity(spec)
        needed = self.entities_for(spec) | set(also_needs)
        try:
            return root, plan_joins(root, needed, self.joins)
        except UnreachableEntityError as error:
            raise InvalidQuerySpecError(str(error)) from None
