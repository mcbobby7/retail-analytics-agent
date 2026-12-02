"""Snapshot tests: the exact SQL for a handful of realistic questions.

Each scenario's SQL and parameters are saved in ``snapshots/<name>.sql``. If the
compiler's output changes, the test fails and shows the difference, so any
change to generated SQL is deliberate and visible in code review.

After an intended change, regenerate the files with:

    UPDATE_SNAPSHOTS=1 pytest tests/unit/infrastructure/semantic/test_compiler_snapshots.py

and review the diff before committing.
"""

import os
from datetime import date
from pathlib import Path

import pytest
import sqlglot

from retail_agent.domain.access import User
from retail_agent.domain.analytics import (
    DateRange,
    Filter,
    FilterOp,
    OrderBy,
    QuerySpec,
    RelativeRange,
    TimeGrain,
    TimeWindow,
)
from retail_agent.infrastructure.privacy.policy_loader import load_privacy_policy
from retail_agent.infrastructure.semantic.compiler import CompiledQuery, SemanticCompiler
from retail_agent.infrastructure.semantic.yaml_loader import load_semantic_model

CONFIG = Path(__file__).parents[4] / "config"
SNAPSHOTS = Path(__file__).parent / "snapshots"
UPDATE = os.environ.get("UPDATE_SNAPSHOTS") == "1"

COMPILER = SemanticCompiler(
    load_semantic_model(CONFIG / "semantic" / "thelook.yaml"),
    load_privacy_policy(CONFIG / "privacy.yaml"),
    "bigquery-public-data.thelook_ecommerce",
)
TODAY = date(2026, 12, 2)

CEO = User.ceo("ceo", "Dana")
DENIM_MANAGER = User.manager("mgr_denim", "Sam", ["Levi's", "Wrangler"])

ORDER_DATE = "order_items.created_at"

SCENARIOS: dict[str, tuple[User, QuerySpec]] = {
    # "What was revenue by category last quarter?"
    "ceo_revenue_by_category_last_quarter": (
        CEO,
        QuerySpec(
            metrics=("revenue",),
            dimensions=("products.category",),
            time=TimeWindow(ORDER_DATE, range=RelativeRange.LAST_QUARTER),
        ),
    ),
    # "How are my brands doing by state?" (scope filter + small-group hiding)
    "manager_revenue_and_customers_by_state": (
        DENIM_MANAGER,
        QuerySpec(metrics=("revenue", "customers"), dimensions=("users.state",), limit=20),
    ),
    # "Show me monthly revenue and average order value for Q1."
    "monthly_revenue_and_aov_q1": (
        CEO,
        QuerySpec(
            metrics=("revenue", "avg_order_value"),
            time=TimeWindow(
                ORDER_DATE,
                grain=TimeGrain.MONTH,
                range=DateRange(date(2026, 1, 1), date(2026, 4, 1)),
            ),
        ),
    ),
    # "Who are our top 10 customers?" (customer ids get pseudonymised later)
    "top_10_customers": (
        CEO,
        QuerySpec(
            metrics=("revenue", "orders_count"),
            dimensions=("order_items.user_id",),
            limit=10,
        ),
    ),
    # "Compare margin for Jeans vs Sweaters across my brands."
    "manager_margin_by_brand_for_two_categories": (
        DENIM_MANAGER,
        QuerySpec(
            metrics=("gross_margin", "margin_pct"),
            dimensions=("products.brand", "products.category"),
            filters=(Filter("products.category", FilterOp.IN, ("Jeans", "Sweaters")),),
            order_by=(OrderBy("margin_pct"),),
        ),
    ),
    # "Which age groups return the most?"
    "return_rate_by_age_group": (
        CEO,
        QuerySpec(
            metrics=("return_rate", "total_items"),
            dimensions=("users.age_group",),
            order_by=(OrderBy("return_rate"),),
        ),
    ),
}


def render(query: CompiledQuery) -> str:
    lines = [
        f"-- @{p.name} {p.type}{'[]' if p.is_array else ''} = {p.value!r}" for p in query.parameters
    ]
    return "\n".join([*lines, query.sql]) + "\n"


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_compiled_sql_matches_snapshot(name: str) -> None:
    user, spec = SCENARIOS[name]
    query = COMPILER.compile(spec, user=user, today=TODAY)
    actual = render(query)
    path = SNAPSHOTS / f"{name}.sql"

    if UPDATE:
        SNAPSHOTS.mkdir(exist_ok=True)
        path.write_text(actual)

    assert path.exists(), f"No snapshot yet for {name}. Run with UPDATE_SNAPSHOTS=1."
    assert actual == path.read_text()
    sqlglot.parse_one(query.sql, read="bigquery")
