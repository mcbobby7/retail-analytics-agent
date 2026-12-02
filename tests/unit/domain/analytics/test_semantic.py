import pytest

from retail_agent.domain.analytics import (
    ColumnRef,
    Dimension,
    DimensionKind,
    Entity,
    Join,
    Metric,
    MetricKind,
    TimeGrain,
)

# --- ColumnRef ---


def test_column_ref_parses_entity_and_column() -> None:
    ref = ColumnRef.parse("order_items.product_id")

    assert ref.entity == "order_items"
    assert ref.column == "product_id"
    assert str(ref) == "order_items.product_id"


@pytest.mark.parametrize("text", ["product_id", "Order_Items.id", "order_items.", "a.b;drop"])
def test_column_ref_rejects_malformed_names(text: str) -> None:
    with pytest.raises(ValueError):
        ColumnRef.parse(text)


# --- Entity ---


def test_entity_holds_table_and_key() -> None:
    entity = Entity(name="orders", table="orders", key="order_id")

    assert entity.key == "order_id"


def test_entity_rejects_names_that_could_inject_sql() -> None:
    with pytest.raises(ValueError):
        Entity(name="orders", table="orders; DROP TABLE users", key="order_id")


# --- Join ---


def test_join_connects_two_entities_in_either_direction() -> None:
    join = Join.parse("order_items.product_id", "products.id")

    assert join.connects("order_items", "products")
    assert join.connects("products", "order_items")
    assert not join.connects("order_items", "users")
    assert join.other_side("products") == "order_items"
    assert join.other_side("order_items") == "products"


def test_join_other_side_rejects_an_unrelated_entity() -> None:
    join = Join.parse("order_items.product_id", "products.id")

    with pytest.raises(ValueError, match="isn't part"):
        join.other_side("users")


def test_join_needs_two_different_entities() -> None:
    with pytest.raises(ValueError, match="two different"):
        Join.parse("users.id", "users.manager_id")


# --- Dimension ---


def test_categorical_dimension_defaults_to_its_column() -> None:
    dimension = Dimension("products.category")

    assert dimension.entity == "products"
    assert dimension.expression == "products.category"
    assert dimension.kind is DimensionKind.CATEGORICAL


def test_dimension_can_use_a_custom_expression() -> None:
    dimension = Dimension(
        "users.age_group",
        sql="CASE WHEN users.age < 25 THEN '<25' WHEN users.age < 45 THEN '25-44' ELSE '45+' END",
    )

    assert dimension.entity == "users"
    assert dimension.expression.startswith("CASE")


def test_time_dimension_knows_its_grains() -> None:
    dimension = Dimension(
        "orders.created_at",
        kind=DimensionKind.TIME,
        grains=frozenset({TimeGrain.MONTH, TimeGrain.QUARTER}),
    )

    assert dimension.supports(TimeGrain.MONTH)
    assert not dimension.supports(TimeGrain.DAY)


def test_time_dimension_without_grains_is_rejected() -> None:
    with pytest.raises(ValueError, match="time grain"):
        Dimension("orders.created_at", kind=DimensionKind.TIME)


def test_categorical_dimension_cannot_have_grains() -> None:
    with pytest.raises(ValueError, match="Only time"):
        Dimension("products.brand", grains=frozenset({TimeGrain.DAY}))


def test_dimension_name_must_be_entity_dot_column() -> None:
    with pytest.raises(ValueError):
        Dimension("category")


# --- Metric ---


def test_simple_metric() -> None:
    revenue = Metric(
        name="revenue",
        sql="SUM(order_items.sale_price)",
        entities=frozenset({"order_items"}),
        filter="order_items.status NOT IN ('Cancelled', 'Returned')",
    )

    assert revenue.kind is MetricKind.SIMPLE
    assert revenue.entities == {"order_items"}


def test_derived_metric() -> None:
    aov = Metric(
        name="avg_order_value",
        sql="SAFE_DIVIDE(revenue, orders_count)",
        kind=MetricKind.DERIVED,
        depends_on=frozenset({"revenue", "orders_count"}),
    )

    assert aov.depends_on == {"revenue", "orders_count"}


def test_metric_needs_sql() -> None:
    with pytest.raises(ValueError, match="SQL expression"):
        Metric(name="revenue", sql="  ", entities=frozenset({"order_items"}))


def test_simple_metric_must_list_its_entities() -> None:
    with pytest.raises(ValueError, match="which entities"):
        Metric(name="revenue", sql="SUM(order_items.sale_price)")


def test_simple_metric_cannot_depend_on_other_metrics() -> None:
    with pytest.raises(ValueError, match="derived metric instead"):
        Metric(
            name="revenue",
            sql="SUM(order_items.sale_price)",
            entities=frozenset({"order_items"}),
            depends_on=frozenset({"orders_count"}),
        )


def test_derived_metric_must_list_what_it_uses() -> None:
    with pytest.raises(ValueError, match="must list"):
        Metric(name="aov", sql="revenue / orders_count", kind=MetricKind.DERIVED)


def test_derived_metric_cannot_depend_on_itself() -> None:
    with pytest.raises(ValueError, match="itself"):
        Metric(
            name="aov",
            sql="aov * 2",
            kind=MetricKind.DERIVED,
            depends_on=frozenset({"aov"}),
        )


def test_derived_metric_cannot_have_its_own_filter() -> None:
    with pytest.raises(ValueError, match="own filter"):
        Metric(
            name="aov",
            sql="SAFE_DIVIDE(revenue, orders_count)",
            kind=MetricKind.DERIVED,
            depends_on=frozenset({"revenue", "orders_count"}),
            filter="order_items.status = 'Complete'",
        )


def test_metric_names_must_be_simple_identifiers() -> None:
    with pytest.raises(ValueError, match="Metric name"):
        Metric(name="Total Revenue", sql="SUM(x.y)", entities=frozenset({"x"}))
