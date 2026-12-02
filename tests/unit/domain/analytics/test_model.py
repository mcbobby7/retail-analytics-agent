import pytest

from retail_agent.domain.analytics import (
    ColumnRef,
    Dimension,
    DimensionKind,
    Entity,
    Filter,
    FilterOp,
    InvalidQuerySpecError,
    Join,
    Metric,
    MetricKind,
    QuerySpec,
    SemanticModel,
    TimeGrain,
    TimeWindow,
)

ENTITIES = {
    "order_items": Entity("order_items", "order_items", "id"),
    "products": Entity("products", "products", "id"),
    "users": Entity("users", "users", "id"),
}
JOINS = (
    Join.parse("order_items.product_id", "products.id"),
    Join.parse("order_items.user_id", "users.id"),
)
DIMENSIONS = {
    "products.brand": Dimension("products.brand"),
    "products.category": Dimension("products.category"),
    "users.state": Dimension("users.state"),
    "order_items.created_at": Dimension(
        "order_items.created_at",
        kind=DimensionKind.TIME,
        grains=frozenset({TimeGrain.MONTH, TimeGrain.QUARTER}),
    ),
}


def simple(name: str, sql: str, *entities: str) -> Metric:
    return Metric(name=name, sql=sql, entities=frozenset(entities))


def derived(name: str, sql: str, *depends_on: str) -> Metric:
    return Metric(name=name, sql=sql, kind=MetricKind.DERIVED, depends_on=frozenset(depends_on))


METRICS = {
    "revenue": simple("revenue", "SUM(order_items.sale_price)", "order_items"),
    "orders_count": simple("orders_count", "COUNT(DISTINCT order_items.order_id)", "order_items"),
    "gross_margin": simple(
        "gross_margin", "SUM(order_items.sale_price - products.cost)", "order_items", "products"
    ),
    "avg_order_value": derived(
        "avg_order_value", "SAFE_DIVIDE(revenue, orders_count)", "revenue", "orders_count"
    ),
    "margin_pct": derived(
        "margin_pct", "SAFE_DIVIDE(gross_margin, revenue)", "gross_margin", "revenue"
    ),
    "margin_per_order": derived(
        "margin_per_order", "margin_pct * avg_order_value", "margin_pct", "avg_order_value"
    ),
}


def build(**overrides: object) -> SemanticModel:
    fields: dict[str, object] = {
        "entities": ENTITIES,
        "joins": JOINS,
        "dimensions": DIMENSIONS,
        "metrics": METRICS,
        "scope_dimension": "products.brand",
        "person_key": ColumnRef.parse("order_items.user_id"),
    }
    fields.update(overrides)
    return SemanticModel(**fields)  # type: ignore[arg-type]


MODEL = build()


# --- Lookups ---


def test_finds_metrics_and_dimensions() -> None:
    assert MODEL.metric("revenue").sql == "SUM(order_items.sale_price)"
    assert MODEL.dimension("users.state").entity == "users"


def test_unknown_metric_suggests_close_names() -> None:
    with pytest.raises(InvalidQuerySpecError, match="Did you mean: revenue"):
        MODEL.metric("revenu")


def test_unknown_dimension_suggests_close_names() -> None:
    with pytest.raises(InvalidQuerySpecError, match=r"Did you mean: products\.category"):
        MODEL.dimension("product.category")


def test_unknown_name_without_close_match_has_no_suggestion() -> None:
    with pytest.raises(InvalidQuerySpecError) as caught:
        MODEL.metric("weather")

    assert "Did you mean" not in str(caught.value)


# --- Derived metrics ---


def test_simple_metric_is_its_own_base() -> None:
    assert MODEL.base_metrics("revenue") == (METRICS["revenue"],)


def test_derived_metric_resolves_to_simple_ones() -> None:
    names = {m.name for m in MODEL.base_metrics("avg_order_value")}

    assert names == {"revenue", "orders_count"}


def test_nested_derived_metrics_resolve_without_duplicates() -> None:
    names = [m.name for m in MODEL.base_metrics("margin_per_order")]

    assert sorted(names) == ["gross_margin", "orders_count", "revenue"]


def test_metric_entities_follow_dependencies() -> None:
    assert MODEL.metric_entities("margin_pct") == {"order_items", "products"}


# --- Startup checks ---


def test_metric_using_unknown_table_is_rejected() -> None:
    bad = {**METRICS, "stock": simple("stock", "SUM(inventory.qty)", "inventory")}

    with pytest.raises(ValueError, match="unknown entity 'inventory'"):
        build(metrics=bad)


def test_join_using_unknown_table_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown entity 'orders'"):
        build(joins=(*JOINS, Join.parse("order_items.order_id", "orders.order_id")))


def test_dependency_on_unknown_metric_is_rejected() -> None:
    bad = {**METRICS, "aov": derived("aov", "revenue / orders", "revenue", "orders")}

    with pytest.raises(ValueError, match="unknown metric 'orders'"):
        build(metrics=bad)


def test_metrics_depending_on_each_other_are_rejected() -> None:
    loop = {
        **METRICS,
        "a": derived("a", "b + 1", "b"),
        "b": derived("b", "a + 1", "a"),
    }

    with pytest.raises(ValueError, match="loop"):
        build(metrics=loop)


def test_scope_dimension_must_exist() -> None:
    with pytest.raises(ValueError, match="Scope dimension"):
        build(scope_dimension="products.supplier")


def test_person_key_entity_must_exist() -> None:
    with pytest.raises(ValueError, match="person key"):
        build(person_key=ColumnRef.parse("customers.id"))


# --- Validating specs ---


def test_valid_spec_passes() -> None:
    MODEL.validate(
        QuerySpec(
            metrics=("revenue", "avg_order_value"),
            dimensions=("products.category",),
            filters=(Filter("users.state", FilterOp.EQ, ("California",)),),
            time=TimeWindow("order_items.created_at", grain=TimeGrain.MONTH),
        )
    )


def test_spec_with_unknown_metric_fails() -> None:
    with pytest.raises(InvalidQuerySpecError, match="no metric called 'profit'"):
        MODEL.validate(QuerySpec(metrics=("profit",)))


def test_spec_filtering_on_unknown_dimension_fails() -> None:
    spec = QuerySpec(metrics=("revenue",), filters=(Filter("users.email", FilterOp.EQ, ("x",)),))

    with pytest.raises(InvalidQuerySpecError, match=r"no dimension called 'users\.email'"):
        MODEL.validate(spec)


def test_dates_cannot_be_grouped_as_plain_dimensions() -> None:
    with pytest.raises(InvalidQuerySpecError, match="is a date"):
        MODEL.validate(QuerySpec(metrics=("revenue",), dimensions=("order_items.created_at",)))


def test_time_window_must_use_a_date_dimension() -> None:
    spec = QuerySpec(metrics=("revenue",), time=TimeWindow("users.state"))

    with pytest.raises(InvalidQuerySpecError, match="isn't a date"):
        MODEL.validate(spec)


def test_time_grain_must_be_supported() -> None:
    spec = QuerySpec(
        metrics=("revenue",), time=TimeWindow("order_items.created_at", grain=TimeGrain.DAY)
    )

    with pytest.raises(InvalidQuerySpecError, match="Pick one of: month, quarter"):
        MODEL.validate(spec)


def test_entities_for_collects_every_table_needed() -> None:
    spec = QuerySpec(
        metrics=("margin_pct",),
        filters=(Filter("users.state", FilterOp.EQ, ("Texas",)),),
    )

    assert MODEL.entities_for(spec) == {"order_items", "products", "users"}
