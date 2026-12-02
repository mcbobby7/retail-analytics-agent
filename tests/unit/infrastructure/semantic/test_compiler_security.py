"""The rules the compiler adds on its own, whatever the model asks for."""

import re
from datetime import date
from pathlib import Path

import pytest

from retail_agent.domain.access import User
from retail_agent.domain.analytics import Filter, FilterOp, QuerySpec
from retail_agent.infrastructure.privacy.policy_loader import load_privacy_policy
from retail_agent.infrastructure.semantic.compiler import (
    CompiledQuery,
    OutputColumn,
    QueryParameter,
    SemanticCompiler,
)
from retail_agent.infrastructure.semantic.yaml_loader import load_semantic_model
from retail_agent.shared.errors import AccessDeniedError, PrivacyViolationError

CONFIG = Path(__file__).parents[4] / "config"
MODEL = load_semantic_model(CONFIG / "semantic" / "thelook.yaml")
PRIVACY = load_privacy_policy(CONFIG / "privacy.yaml")
COMPILER = SemanticCompiler(MODEL, PRIVACY, "bigquery-public-data.thelook_ecommerce")

CEO = User.ceo("ceo", "Dana")
SAM = User.manager("mgr_denim", "Sam", ["Levi's", "Wrangler"])


def compile_(spec: QuerySpec, user: User = SAM) -> CompiledQuery:
    return COMPILER.compile(spec, user=user, today=date(2026, 12, 2))


def flat(sql: str) -> str:
    one_line = " ".join(sql.split())
    return re.sub(r"\s+\)", ")", re.sub(r"\(\s+", "(", one_line))


def param(query: CompiledQuery, name: str) -> QueryParameter:
    return next(p for p in query.parameters if p.name == name)


# --- Brand scope ---


def test_manager_queries_are_always_limited_to_their_brands() -> None:
    query = compile_(QuerySpec(metrics=("revenue",)))

    assert "products.brand IN UNNEST(@scope_brands)" in flat(query.sql)
    assert param(query, "scope_brands").value == ("Levi's", "Wrangler")
    assert param(query, "scope_brands").is_array


def test_brand_scope_pulls_in_the_products_table_even_if_not_asked_for() -> None:
    query = compile_(QuerySpec(metrics=("revenue",), dimensions=("users.country",)))

    assert "LEFT JOIN `bigquery-public-data.thelook_ecommerce.products`" in flat(query.sql)


def test_ceo_queries_have_no_brand_filter() -> None:
    query = compile_(QuerySpec(metrics=("revenue",)), user=CEO)

    assert "scope_brands" not in query.sql
    assert "products" not in query.sql


def test_manager_can_filter_to_one_of_their_own_brands() -> None:
    spec = QuerySpec(
        metrics=("revenue",), filters=(Filter("products.brand", FilterOp.EQ, ("levi's",)),)
    )

    query = compile_(spec)

    # Both their filter and the scope filter apply.
    assert "products.brand = @p0" in flat(query.sql)
    assert "products.brand IN UNNEST(@scope_brands)" in flat(query.sql)


def test_asking_for_another_brand_by_name_is_refused_clearly() -> None:
    spec = QuerySpec(
        metrics=("revenue",),
        filters=(Filter("products.brand", FilterOp.IN, ("Levi's", "Nike")),),
    )

    with pytest.raises(AccessDeniedError) as caught:
        compile_(spec)

    assert caught.value.user_message == "Nike isn't one of the brands you have access to."


def test_excluding_other_brands_is_fine() -> None:
    # NOT IN can only narrow the result further, so it's never a way around the scope.
    spec = QuerySpec(
        metrics=("revenue",), filters=(Filter("products.brand", FilterOp.NOT_IN, ("Nike",)),)
    )

    compile_(spec)


# --- PII ---


def pii_model_compiler(tmp_path: Path) -> SemanticCompiler:
    """A model where someone wrongly added a PII column to the menu."""
    text = (CONFIG / "semantic" / "thelook.yaml").read_text()
    text = text.replace(
        "  products.name:\n",
        "  users.email:\n    description: oops\n  products.name:\n",
        1,
    )
    path = tmp_path / "m.yaml"
    path.write_text(text)
    return SemanticCompiler(load_semantic_model(path), PRIVACY, "dataset.thelook")


def test_pii_is_blocked_even_if_it_ends_up_in_the_config(tmp_path: Path) -> None:
    compiler = pii_model_compiler(tmp_path)

    with pytest.raises(PrivacyViolationError):
        compiler.compile(
            QuerySpec(metrics=("revenue",), dimensions=("users.email",)),
            user=CEO,
            today=date(2026, 12, 2),
        )


def test_filtering_on_pii_is_blocked_too(tmp_path: Path) -> None:
    compiler = pii_model_compiler(tmp_path)
    spec = QuerySpec(
        metrics=("revenue",),
        filters=(Filter("users.email", FilterOp.EQ, ("someone@example.com",)),),
    )

    with pytest.raises(PrivacyViolationError):
        compiler.compile(spec, user=CEO, today=date(2026, 12, 2))


# --- Per-customer results ---


def test_top_customers_is_allowed_and_flagged_for_pseudonyms() -> None:
    query = compile_(
        QuerySpec(metrics=("revenue",), dimensions=("order_items.user_id",), limit=10),
        user=CEO,
    )

    assert query.columns[0] == OutputColumn(
        "user_id", "order_items.user_id", "dimension", pseudonymize=True
    )


def test_demographics_cannot_be_shown_per_customer() -> None:
    spec = QuerySpec(metrics=("revenue",), dimensions=("order_items.user_id", "users.state"))

    with pytest.raises(PrivacyViolationError, match="aggregate-only") as caught:
        compile_(spec, user=CEO)

    assert "group totals" in caught.value.user_message


def test_per_customer_results_cannot_be_filtered_by_demographics_either() -> None:
    # "Top customers in Texas" would reveal each listed customer's state.
    spec = QuerySpec(
        metrics=("revenue",),
        dimensions=("order_items.user_id",),
        filters=(Filter("users.state", FilterOp.EQ, ("Texas",)),),
    )

    with pytest.raises(PrivacyViolationError):
        compile_(spec, user=CEO)


def test_age_group_counts_as_a_demographic() -> None:
    # users.age_group is an expression over users.age, which is aggregate-only.
    spec = QuerySpec(metrics=("revenue",), dimensions=("order_items.user_id", "users.age_group"))

    with pytest.raises(PrivacyViolationError):
        compile_(spec, user=CEO)


# --- Small groups ---


def test_grouping_by_demographics_hides_small_groups() -> None:
    query = compile_(QuerySpec(metrics=("revenue",), dimensions=("users.state",)), user=CEO)

    assert "HAVING COUNT(DISTINCT order_items.user_id) >= @min_group_size" in flat(query.sql)
    assert param(query, "min_group_size") == QueryParameter("min_group_size", "INT64", 5)


def test_filtering_by_demographics_hides_small_groups_too() -> None:
    # Revenue "for Wyoming" is still about a group of people, however small.
    spec = QuerySpec(
        metrics=("revenue",), filters=(Filter("users.state", FilterOp.EQ, ("Wyoming",)),)
    )

    assert "HAVING" in compile_(spec, user=CEO).sql


def test_non_demographic_queries_have_no_group_limit() -> None:
    query = compile_(QuerySpec(metrics=("revenue",), dimensions=("products.category",)))

    assert "HAVING" not in query.sql


def test_group_limit_comes_from_the_policy(tmp_path: Path) -> None:
    strict_file = tmp_path / "privacy.yaml"
    strict_file.write_text(
        (CONFIG / "privacy.yaml").read_text().replace("min_group_size: 5", "min_group_size: 20")
    )
    compiler = SemanticCompiler(MODEL, load_privacy_policy(strict_file), "dataset.thelook")

    query = compiler.compile(
        QuerySpec(metrics=("revenue",), dimensions=("users.gender",)),
        user=CEO,
        today=date(2026, 12, 2),
    )

    assert param(query, "min_group_size").value == 20


# --- Everything at once ---


def test_manager_asking_for_revenue_by_state() -> None:
    query = compile_(QuerySpec(metrics=("revenue",), dimensions=("users.state",)))
    sql = flat(query.sql)

    assert "products.brand IN UNNEST(@scope_brands)" in sql
    assert "HAVING COUNT(DISTINCT order_items.user_id) >= @min_group_size" in sql
    assert sql.index("WHERE") < sql.index("GROUP BY") < sql.index("HAVING") < sql.index("ORDER")
