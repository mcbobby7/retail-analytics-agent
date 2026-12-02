"""Working out which joins a query needs.

The joins in config form a small graph (tables are nodes, joins are edges).
Given a starting table and the tables a query touches, we walk the graph from
the start and take the shortest route to each table. Since the model never
writes joins itself, it can't invent a wrong one.

Ties are broken by the order joins appear in config, so the same query always
compiles to the same SQL.
"""

from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from retail_agent.domain.analytics.semantic import Join


@dataclass(frozen=True, slots=True)
class JoinStep:
    """Bring ``entity`` into the query using ``join``. Its other side is already there."""

    entity: str
    join: Join


class UnreachableEntityError(ValueError):
    pass


def plan_joins(root: str, needed: Iterable[str], joins: Sequence[Join]) -> tuple[JoinStep, ...]:
    """The joins that connect ``root`` to every entity in ``needed``, in a safe order."""
    parent: dict[str, JoinStep | None] = {root: None}
    depth = {root: 0}
    queue = deque([root])
    while queue:
        current = queue.popleft()
        for join in joins:
            if current not in join.entities:
                continue
            neighbour = join.other_side(current)
            if neighbour not in parent:
                parent[neighbour] = JoinStep(neighbour, join)
                depth[neighbour] = depth[current] + 1
                queue.append(neighbour)

    steps: dict[str, JoinStep] = {}
    for entity in sorted(set(needed) - {root}):
        if entity not in parent:
            raise UnreachableEntityError(f"There's no join path from {root!r} to {entity!r}.")
        cursor: str = entity
        while (step := parent[cursor]) is not None:
            steps.setdefault(cursor, step)
            cursor = step.join.other_side(cursor)

    # Closer tables first, so each join's other side is always already in the query.
    return tuple(sorted(steps.values(), key=lambda s: (depth[s.entity], s.entity)))
