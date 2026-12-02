import re
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
import sqlglot

from retail_agent.domain.access import User
from retail_agent.domain.analytics import (
    DateRange,
    Filter,
    FilterOp,
    InvalidQuerySpecError,
    OrderBy,
    QuerySpec,
    RelativeRange,
    TimeGrain,
    TimeWindow,
)
from retail_agent.infrastructure.privacy.policy_loader import load_privacy_policy
from retail_agent.infrastructure.semantic.compiler import (
    CompiledQuery,
    OutputColumn,
    QueryParameter,
    SemanticCompiler,
)
from retail_agent.infrastructure.semantic.yaml_loader import load_semantic_model

CONFIG = Path(__file__).parents[4] / "config"
THELOOK = CONFIG / "semantic" / "thelook.yaml"
PRIVACY = load_privacy_policy(CONFIG / "privacy.yaml")
DATASET = "bigquery-public-data.thelook_ecommerce"
TODAY = date(2026, 12, 2)

COMPILER = SemanticCompiler(load_semantic_model(THELOOK), PRIVACY, DATASET)

# The CEO sees every brand, so these tests aren't affected by access rules.
# Brand scope, PII and small groups have their own tests in test_compiler_security.py.
CEO = User.ceo("ceo", "Dana")


def compile_(spec: QuerySpec) -> CompiledQuery:
    return COMPILER.compile(spec, user=CEO, today=TODAY)


def flat(sql: str) -> str:
    """SQL on one line with single spaces, so assertions don't depend on formatting."""
    one_line = " ".join(sql.split())
    return re.sub(r"\s+\)", ")", re.sub(r"\(\s+", "(", one_line))


# --- Basics ---


def test_simple_total() -> None:
    query = compile_(QuerySpec(metrics=("total_items",)))

    assert flat(query.sql) == (
        "SELECT COUNT(order_items.id) AS total_items "
        f"FROM `{DATASET}.order_items` AS order_items "
        "ORDER BY total_items DESC LIMIT 100"
    )
    assert query.parameters == ()
    assert query.columns == (OutputColumn("total_items", "total_items", "metric"),)


def test_output_is_valid_bigquery_sql() -> None:
    query = compile_(
        QuerySpec(
            metrics=("revenue", "margin_pct"),
            dimensions=("products.category", "users.age_group"),
            time=TimeWindow("order_items.created_at", grain=TimeGrain.MONTH),
        )
    )

    sqlglot.parse_one(query.sql, read="bigquery")  # raises if it isn't


def test_tables_are_fully_qualified_and_joined_from_the_plan() -> None:
    query = compile_(QuerySpec(metrics=("revenue",), dimensions=("products.brand",)))

    assert f"FROM `{DATASET}.order_items` AS order_items" in flat(query.sql)
    assert (
        f"LEFT JOIN `{DATASET}.products` AS products ON order_items.product_id = products.id"
        in flat(query.sql)
    )


def test_bad_dataset_name_is_rejected() -> None:
    with pytest.raises(ValueError, match="dataset"):
        SemanticCompiler(load_semantic_model(THELOOK), PRIVACY, "x`; DROP TABLE users; --")


# --- Metrics ---


def test_metric_filter_goes_inside_the_aggregate_not_the_where() -> None:
    query = compile_(QuerySpec(metrics=("revenue", "cancelled_items")))
    sql = flat(query.sql)

    assert (
        "SUM(IF(NOT order_items.status IN ('Cancelled', 'Returned'), "
        "order_items.sale_price, NULL)) AS revenue"
    ) in sql
    assert "COUNT(IF(order_items.status = 'Cancelled', order_items.id, NULL))" in sql
    assert "WHERE" not in sql


def test_count_distinct_keeps_distinct_with_a_filter() -> None:
    sql = flat(compile_(QuerySpec(metrics=("customers",))).sql)

    assert "COUNT(DISTINCT IF(order_items.status <> 'Cancelled', order_items.user_id, NULL))" in sql


def test_derived_metric_is_built_from_its_parts() -> None:
    sql = flat(compile_(QuerySpec(metrics=("avg_order_value",))).sql)

    assert sql.startswith("SELECT SAFE_DIVIDE((SUM(IF(")
    assert "COUNT(DISTINCT IF(order_items.status <> 'Cancelled', order_items.order_id" in sql


def test_metric_needing_another_table_pulls_in_its_join() -> None:
    sql = flat(compile_(QuerySpec(metrics=("gross_margin",))).sql)

    assert "order_items.sale_price - products.cost" in sql
    assert "LEFT JOIN" in sql


# --- Dimensions ---


def test_dimensions_are_grouped_with_short_names() -> None:
    query = compile_(QuerySpec(metrics=("revenue",), dimensions=("products.category",)))

    assert "products.category AS category" in flat(query.sql)
    assert "GROUP BY category" in flat(query.sql)
    assert query.columns[0] == OutputColumn("category", "products.category", "dimension")


def test_dimension_expressions_come_from_config() -> None:
    sql = flat(compile_(QuerySpec(metrics=("customers",), dimensions=("users.age_group",))).sql)

    assert "CASE WHEN users.age < 25 THEN 'Under 25'" in sql
    assert "END AS age_group" in sql


def test_clashing_short_names_fall_back_to_full_names(tmp_path: Path) -> None:
    text = THELOOK.read_text().replace(
        "  products.name:\n", "  users.state:\n    description: dup\n  products.state:\n", 1
    )
    path = tmp_path / "m.yaml"
    path.write_text(text)
    compiler = SemanticCompiler(load_semantic_model(path), PRIVACY, DATASET)

    query = compiler.compile(
        QuerySpec(metrics=("revenue",), dimensions=("products.state", "users.state")),
        user=CEO,
        today=TODAY,
    )

    assert [c.name for c in query.columns[:2]] == ["products_state", "users_state"]


# --- Filters are always parameters ---


def test_equality_filter_uses_a_parameter() -> None:
    query = compile_(
        QuerySpec(
            metrics=("revenue",),
            filters=(Filter("products.category", FilterOp.EQ, ("Jeans",)),),
        )
    )

    assert "WHERE (products.category = @p0)" in flat(query.sql)
    assert query.parameters == (QueryParameter("p0", "STRING", "Jeans"),)


def test_in_and_not_in_use_array_parameters() -> None:
    query = compile_(
        QuerySpec(
            metrics=("revenue",),
            filters=(
                Filter("users.state", FilterOp.IN, ("Texas", "Ohio")),
                Filter("products.brand", FilterOp.NOT_IN, ("Nike",)),
            ),
        )
    )
    sql = flat(query.sql)

    assert "users.state IN UNNEST(@p0)" in sql
    assert "NOT products.brand IN UNNEST(@p1)" in sql
    assert query.parameters[0] == QueryParameter("p0", "STRING", ("Texas", "Ohio"), is_array=True)


def test_sql_injection_in_a_filter_value_never_reaches_the_sql() -> None:
    nasty = "x' OR '1'='1'; DROP TABLE users; --"
    query = compile_(
        QuerySpec(metrics=("revenue",), filters=(Filter("products.brand", FilterOp.EQ, (nasty,)),))
    )

    assert nasty not in query.sql
    assert "DROP" not in query.sql
    assert query.parameters[0].value == nasty


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ((1,), "INT64"),
        ((1.5,), "FLOAT64"),
        ((1, 2.5), "FLOAT64"),
        ((True,), "BOOL"),
        (("a",), "STRING"),
    ],
)
def test_parameter_types_are_inferred(values: tuple[object, ...], expected: str) -> None:
    query = compile_(
        QuerySpec(
            metrics=("revenue",),
            filters=(Filter("users.state", FilterOp.IN, values),),  # type: ignore[arg-type]
        )
    )

    assert query.parameters[0].type == expected


@pytest.mark.parametrize("values", [("a", 1), (True, 1)])
def test_mixed_value_types_are_rejected(values: tuple[object, ...]) -> None:
    spec = QuerySpec(
        metrics=("revenue",),
        filters=(Filter("users.state", FilterOp.IN, values),),  # type: ignore[arg-type]
    )

    with pytest.raises(InvalidQuerySpecError, match="mixes"):
        compile_(spec)


# --- Time ---


def test_relative_time_range_becomes_timestamp_parameters() -> None:
    query = compile_(
        QuerySpec(
            metrics=("revenue",),
            time=TimeWindow("order_items.created_at", range=RelativeRange.LAST_QUARTER),
        )
    )

    assert "order_items.created_at >= @time_start AND order_items.created_at < @time_end" in flat(
        query.sql
    )
    assert query.parameters == (
        QueryParameter("time_start", "TIMESTAMP", datetime(2026, 7, 1, tzinfo=UTC)),
        QueryParameter("time_end", "TIMESTAMP", datetime(2026, 10, 1, tzinfo=UTC)),
    )


def test_fixed_date_range() -> None:
    q1 = DateRange(date(2026, 1, 1), date(2026, 4, 1))
    query = compile_(
        QuerySpec(metrics=("revenue",), time=TimeWindow("order_items.created_at", range=q1))
    )

    assert query.parameters[0].value == datetime(2026, 1, 1, tzinfo=UTC)
    assert query.parameters[1].value == datetime(2026, 4, 1, tzinfo=UTC)


def test_all_time_adds_no_date_filter() -> None:
    query = compile_(QuerySpec(metrics=("revenue",), time=TimeWindow("order_items.created_at")))

    assert "WHERE" not in query.sql
    assert query.parameters == ()


@pytest.mark.parametrize(
    ("grain", "sql"),
    [
        (TimeGrain.DAY, "DAY"),
        (TimeGrain.WEEK, "ISOWEEK"),
        (TimeGrain.MONTH, "MONTH"),
        (TimeGrain.QUARTER, "QUARTER"),
        (TimeGrain.YEAR, "YEAR"),
    ],
)
def test_time_grain_groups_by_truncated_date(grain: TimeGrain, sql: str) -> None:
    query = compile_(
        QuerySpec(metrics=("revenue",), time=TimeWindow("order_items.created_at", grain=grain))
    )

    assert f"DATE_TRUNC(DATE(order_items.created_at), {sql}) AS {grain}" in flat(query.sql)
    assert f"GROUP BY {grain}" in flat(query.sql)
    assert query.columns[0] == OutputColumn(str(grain), "order_items.created_at", "time")


# --- Ordering ---


def test_time_series_default_to_date_order() -> None:
    query = compile_(
        QuerySpec(
            metrics=("revenue",),
            time=TimeWindow("order_items.created_at", grain=TimeGrain.MONTH),
        )
    )

    assert "ORDER BY month ASC" in flat(query.sql)


def test_explicit_ordering_uses_output_names() -> None:
    query = compile_(
        QuerySpec(
            metrics=("revenue", "customers"),
            dimensions=("products.category",),
            order_by=(OrderBy("customers"), OrderBy("products.category", descending=False)),
            limit=10,
        )
    )

    assert "ORDER BY customers DESC, category ASC LIMIT 10" in flat(query.sql)


# --- Invalid specs ---


def test_unknown_metric_is_rejected_before_any_sql_is_built() -> None:
    with pytest.raises(InvalidQuerySpecError, match="Did you mean"):
        compile_(QuerySpec(metrics=("revnue",)))


def test_pii_is_not_on_the_menu() -> None:
    spec = QuerySpec(metrics=("revenue",), dimensions=("users.email",))

    with pytest.raises(InvalidQuerySpecError, match="no dimension called"):
        compile_(spec)
