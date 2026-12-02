from pathlib import Path

import pytest

from retail_agent.domain.analytics import (
    Filter,
    FilterOp,
    InvalidQuerySpecError,
    Join,
    JoinStep,
    QuerySpec,
    plan_joins,
)
from retail_agent.domain.analytics.joins import UnreachableEntityError
from retail_agent.infrastructure.semantic.yaml_loader import load_semantic_model

# Same shape as thelook: order_items is the hub, with a second route to users via orders.
JOINS = (
    Join.parse("order_items.order_id", "orders.order_id"),
    Join.parse("order_items.product_id", "products.id"),
    Join.parse("order_items.user_id", "users.id"),
    Join.parse("orders.user_id", "users.id"),
)

MODEL = load_semantic_model(Path(__file__).parents[4] / "config" / "semantic" / "thelook.yaml")


def entities(steps: tuple[JoinStep, ...]) -> list[str]:
    return [s.entity for s in steps]


# --- plan_joins ---


def test_nothing_to_join_when_only_the_root_is_needed() -> None:
    assert plan_joins("order_items", {"order_items"}, JOINS) == ()


def test_direct_join() -> None:
    (step,) = plan_joins("order_items", {"products"}, JOINS)

    assert step.entity == "products"
    assert step.join == Join.parse("order_items.product_id", "products.id")


def test_takes_the_shortest_route() -> None:
    # users can be reached directly or via orders; the direct join wins.
    (step,) = plan_joins("order_items", {"users"}, JOINS)

    assert step.join == Join.parse("order_items.user_id", "users.id")


def test_pulls_in_tables_on_the_way() -> None:
    # From orders, products is only reachable through order_items.
    steps = plan_joins("orders", {"products"}, JOINS)

    assert entities(steps) == ["order_items", "products"]


def test_closer_tables_come_first_so_joins_are_always_valid() -> None:
    steps = plan_joins("orders", {"products", "users", "order_items"}, JOINS)

    # Each step's other side is either the root or added by an earlier step.
    present = {"orders"}
    for step in steps:
        assert step.join.other_side(step.entity) in present
        present.add(step.entity)


def test_each_table_is_joined_once() -> None:
    steps = plan_joins("order_items", {"orders", "users", "products"}, JOINS)

    assert sorted(entities(steps)) == ["orders", "products", "users"]


def test_same_input_always_gives_the_same_plan() -> None:
    first = plan_joins("order_items", {"users", "products", "orders"}, JOINS)
    second = plan_joins("order_items", {"orders", "products", "users"}, JOINS)

    assert first == second


def test_unreachable_table_is_an_error() -> None:
    with pytest.raises(UnreachableEntityError, match="no join path"):
        plan_joins("order_items", {"inventory"}, JOINS)


# --- On the real thelook model ---


def test_root_is_the_table_every_metric_is_computed_on() -> None:
    spec = QuerySpec(metrics=("revenue", "orders_count"))

    assert MODEL.root_entity(spec) == "order_items"


def test_root_prefers_the_best_connected_table() -> None:
    # gross_margin uses order_items and products; order_items is the hub.
    assert MODEL.root_entity(QuerySpec(metrics=("gross_margin",))) == "order_items"


def test_join_plan_for_a_realistic_question() -> None:
    spec = QuerySpec(
        metrics=("revenue",),
        dimensions=("products.category",),
        filters=(Filter("users.state", FilterOp.EQ, ("California",)),),
    )

    root, steps = MODEL.join_plan(spec)

    assert root == "order_items"
    assert sorted(entities(steps)) == ["products", "users"]


def test_join_plan_can_pull_in_extra_tables_for_access_rules() -> None:
    root, steps = MODEL.join_plan(QuerySpec(metrics=("revenue",)), also_needs={"products"})

    assert root == "order_items"
    assert entities(steps) == ["products"]


def test_metrics_with_no_shared_table_cannot_be_combined(tmp_path: Path) -> None:
    text = """
entities:
  order_items: {table: order_items, key: id}
  users: {table: users, key: id}
joins:
  - [order_items.user_id, users.id]
dimensions:
  users.state:
metrics:
  revenue: {sql: SUM(order_items.sale_price)}
  signups: {sql: COUNT(users.id)}
security: {scope_dimension: users.state, person_key: users.id}
"""
    path = tmp_path / "m.yaml"
    path.write_text(text)
    model = load_semantic_model(path)

    with pytest.raises(InvalidQuerySpecError, match="can't be combined"):
        model.root_entity(QuerySpec(metrics=("revenue", "signups")))
