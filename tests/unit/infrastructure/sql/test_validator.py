"""The fallback SQL validator: what the model may and may not run on its own."""

import re
from pathlib import Path

import pytest

from retail_agent.domain.access import User
from retail_agent.domain.analytics import OutputColumn, QueryParameter, SqlQuery
from retail_agent.infrastructure.privacy.policy_loader import load_privacy_policy
from retail_agent.infrastructure.sql.validator import FallbackSqlValidator
from retail_agent.shared.errors import PrivacyViolationError, QueryRejectedError

CONFIG = Path(__file__).parents[4] / "config"
DATASET = "bigquery-public-data.thelook_ecommerce"
VALIDATOR = FallbackSqlValidator(
    load_privacy_policy(CONFIG / "privacy.yaml"),
    DATASET,
    frozenset({"orders", "order_items", "products", "users"}),
)

CEO = User.ceo("ceo", "Dana")
SAM = User.manager("mgr_denim", "Sam", ["Levi's", "Wrangler"])


def check(sql: str, user: User = CEO) -> SqlQuery:
    return VALIDATOR.validate(sql, user=user)


def flat(sql: str) -> str:
    one_line = " ".join(sql.split())
    return re.sub(r"\s+\)", ")", re.sub(r"\(\s+", "(", one_line))


def rejected(sql: str, user: User = CEO) -> str:
    with pytest.raises(QueryRejectedError) as caught:
        check(sql, user)
    return caught.value.detail


# --- What's allowed ---


def test_a_normal_analytical_query_passes_and_gets_fully_qualified() -> None:
    query = check(
        "SELECT p.category, SUM(oi.sale_price) AS revenue "
        "FROM order_items oi JOIN products p ON p.id = oi.product_id GROUP BY 1"
    )

    sql = flat(query.sql)
    assert "FROM `bigquery-public-data`.thelook_ecommerce.order_items AS oi" in sql
    assert "JOIN `bigquery-public-data`.thelook_ecommerce.products AS p" in sql
    assert query.parameters == ()
    assert [c.name for c in query.columns] == ["category", "revenue"]


def test_already_qualified_tables_are_fine() -> None:
    check(f"SELECT COUNT(*) AS n FROM `{DATASET}.orders`")
    check("SELECT COUNT(*) AS n FROM thelook_ecommerce.orders")


def test_ctes_and_unions_are_allowed() -> None:
    check(
        "WITH monthly AS (SELECT DATE_TRUNC(DATE(created_at), MONTH) AS m, COUNT(*) AS n "
        "FROM orders GROUP BY 1) SELECT m, n FROM monthly "
        "UNION ALL SELECT DATE '2020-01-01', 0"
    )


# --- 1. Read-only, single statement ---


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM orders WHERE TRUE",
        "UPDATE orders SET status = 'x' WHERE TRUE",
        "INSERT INTO orders (order_id) VALUES (1)",
        "DROP TABLE orders",
        "CREATE TABLE x AS SELECT 1 AS a",
    ],
)
def test_anything_that_writes_is_refused(sql: str) -> None:
    assert "read-only" in rejected(sql)


def test_only_one_statement() -> None:
    assert "one SQL statement" in rejected("SELECT 1 AS a; SELECT 2 AS b")


def test_garbage_is_refused_with_a_parse_error() -> None:
    assert "couldn't be parsed" in rejected("SELEC revenue FROM")


# --- 2. Tables ---


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT table_name FROM thelook_ecommerce.INFORMATION_SCHEMA.TABLES",
        "SELECT COUNT(*) AS n FROM `other-project.thelook_ecommerce.orders`",
        "SELECT COUNT(*) AS n FROM other_dataset.orders",
        "SELECT COUNT(*) AS n FROM events",
    ],
)
def test_only_our_four_tables_are_reachable(sql: str) -> None:
    assert "You can only use" in rejected(sql)


def test_table_functions_are_refused() -> None:
    assert "Table functions" in rejected("SELECT * FROM EXTERNAL_QUERY('conn', 'SELECT 1')")


# --- 3. PII ---


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT email FROM users",
        "SELECT COUNT(*) AS n FROM users WHERE email LIKE '%@gmail.com'",
        "SELECT u.first_name, COUNT(*) AS n FROM users u GROUP BY 1",
        "SELECT COUNT(*) AS n FROM users u JOIN orders o ON o.user_id = u.id "
        "ORDER BY ANY_VALUE(u.street_address)",
        "SELECT TO_JSON_STRING(u) AS j FROM users u",
    ],
)
def test_pii_is_refused_wherever_it_appears(sql: str) -> None:
    with pytest.raises(PrivacyViolationError):
        check(sql)


def test_select_star_is_refused() -> None:
    assert "SELECT *" in rejected("SELECT * FROM products")
    assert "List the columns" in rejected("SELECT p.* FROM products p")


def test_count_star_is_fine() -> None:
    check("SELECT COUNT(*) AS n FROM products")


# --- 4. Demographics ---


def test_demographics_point_the_model_to_the_semantic_layer() -> None:
    detail = rejected("SELECT country, COUNT(*) AS n FROM users GROUP BY 1")

    assert "query_metrics" in detail


# --- 5. Customer ids ---


def test_returned_customer_ids_are_flagged_for_pseudonyms() -> None:
    query = check("SELECT user_id, SUM(sale_price) AS spend FROM order_items GROUP BY 1 LIMIT 10")

    assert query.columns[0] == OutputColumn("user_id", "user_id", "column", pseudonymize=True)
    assert not query.columns[1].pseudonymize


def test_ids_stay_flagged_when_renamed_through_a_cte() -> None:
    query = check(
        "WITH b AS (SELECT user_id AS buyer FROM order_items) SELECT x.buyer AS shopper FROM b x"
    )

    assert query.columns[0].pseudonymize


def test_users_id_is_a_customer_id_but_products_id_is_not() -> None:
    query = check("SELECT u.id AS uid, p.id AS pid FROM users u, products p")

    assert [c.pseudonymize for c in query.columns] == [True, False]


@pytest.mark.parametrize(
    "expression",
    ["CAST(user_id AS STRING)", "CONCAT('x', CAST(user_id AS STRING))", "MIN(user_id)"],
)
def test_ids_cannot_be_disguised_in_the_output(expression: str) -> None:
    detail = rejected(f"SELECT {expression} AS v FROM order_items GROUP BY user_id")

    assert "returned as they are or counted" in detail


def test_counting_ids_and_using_them_in_windows_is_fine() -> None:
    check(
        "SELECT COUNT(DISTINCT user_id) AS customers, "
        "ROW_NUMBER() OVER (PARTITION BY user_id ORDER BY created_at) AS nth "
        "FROM order_items"
    )


# --- 6. Parameters ---


def test_the_model_cannot_use_our_scope_parameter() -> None:
    assert "parameters" in rejected(
        "SELECT COUNT(*) AS n FROM products WHERE brand IN UNNEST(@scope_brands)"
    )


# --- 7. Brand scope ---


def test_ceo_queries_are_not_scoped() -> None:
    query = check("SELECT brand, COUNT(*) AS n FROM products GROUP BY 1")

    assert "scope_brands" not in query.sql


def test_every_table_is_swapped_for_a_scoped_version_for_managers() -> None:
    query = check(
        "SELECT o.status, COUNT(*) AS n FROM orders o "
        "JOIN order_items oi ON oi.order_id = o.order_id "
        "JOIN products p ON p.id = oi.product_id GROUP BY 1",
        user=SAM,
    )

    sql = flat(query.sql)
    assert sql.count("IN UNNEST(@scope_brands)") == 3
    assert ") AS o " in sql
    assert ") AS oi " in sql
    assert ") AS p " in sql
    assert query.parameters == (
        QueryParameter("scope_brands", "STRING", ("Levi's", "Wrangler"), is_array=True),
    )


def test_scope_applies_inside_ctes_too() -> None:
    query = check(
        "WITH x AS (SELECT product_id FROM order_items) SELECT COUNT(*) AS n FROM x",
        user=SAM,
    )

    assert "@scope_brands" in query.sql
    assert flat(query.sql).endswith("FROM x")


def test_customers_are_scoped_through_their_purchases() -> None:
    query = check("SELECT COUNT(*) AS n FROM users", user=SAM)

    assert "EXISTS" in query.sql
    assert "_oi.user_id = _u.id" in query.sql
