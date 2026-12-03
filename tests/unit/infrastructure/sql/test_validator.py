"""The fallback SQL validator: what the model may and may not run on its own."""

import re
from pathlib import Path

import pytest

from retail_agent.domain.access import User
from retail_agent.domain.analytics import OutputColumn, QueryParameter, SqlQuery
from retail_agent.domain.knowledge import Trio
from retail_agent.infrastructure.knowledge.trio_files import load_trios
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


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT s FROM order_items oi, UNNEST([oi.user_id]) AS s",
        "SELECT s FROM order_items oi, UNNEST([CAST(oi.user_id AS STRING)]) AS s",
        "SELECT TO_JSON_STRING(t) AS j FROM (SELECT user_id FROM orders) t",
        "SELECT t FROM (SELECT user_id FROM orders) t",
        "WITH b AS (SELECT user_id FROM orders) SELECT TO_JSON_STRING(b) AS j FROM b",
        # BigQuery reads this as the whole row, even though there's a column called b.
        "WITH b AS (SELECT user_id, 1 AS b FROM orders) SELECT TO_JSON_STRING(b) AS j FROM b",
        "SELECT x.id AS a FROM users x WHERE EXISTS (SELECT x.id FROM products x)",
        "SELECT x.brand AS a FROM (SELECT user_id AS brand FROM orders) x "
        "WHERE EXISTS (SELECT x.id FROM products x)",
        "SELECT val FROM orders UNPIVOT(val FOR col IN (user_id))",
        "WITH t(a) AS (SELECT user_id FROM orders) SELECT a FROM t",
        "SELECT (SELECT user_id FROM orders LIMIT 1) AS v FROM products",
        "SELECT v FROM UNNEST(ARRAY(SELECT user_id FROM orders)) AS v",
        # Working the id out without ever selecting it.
        "SELECT n FROM orders o JOIN UNNEST(GENERATE_ARRAY(1, 99999)) AS n ON n = o.user_id",
        "SELECT COUNT(*) AS n FROM orders WHERE user_id = 42",
        "SELECT COUNT(*) AS n FROM orders WHERE user_id BETWEEN 1 AND 50",
        "SELECT COUNTIF(user_id < 500) AS n FROM orders",
        "SELECT id AS c, ROW_NUMBER() OVER (ORDER BY id) AS n FROM users",
        "SELECT n FROM (SELECT ROW_NUMBER() OVER () AS n FROM orders) "
        "WHERE n IN (SELECT user_id FROM orders)",
        # A made-up user_id next to a readable copy, joined to the real ones.
        "SELECT g.n FROM (SELECT ROW_NUMBER() OVER () AS user_id, ROW_NUMBER() OVER () AS n "
        "FROM orders) g JOIN orders o ON o.user_id = g.user_id",
        "SELECT g.n FROM (SELECT ROW_NUMBER() OVER () AS user_id, ROW_NUMBER() OVER () AS n "
        "FROM orders) g JOIN orders o USING (user_id)",
        "SELECT g.n FROM (SELECT user_id AS x, 1 AS n FROM orders UNION ALL "
        "SELECT order_id, order_id FROM orders) g JOIN orders o ON o.user_id = g.x",
        "SELECT g.n FROM UNNEST([STRUCT(1 AS user_id, 1 AS n)]) g JOIN orders o USING (user_id)",
        "SELECT n FROM (SELECT ROW_NUMBER() OVER () AS id, ROW_NUMBER() OVER () AS n FROM orders) "
        "JOIN orders o ON id = o.user_id WHERE EXISTS (SELECT 1 FROM users)",
        "SELECT p.id AS pid FROM products p JOIN users u USING (id)",
        "SELECT n FROM UNNEST(GENERATE_ARRAY(1, 9)) AS n WITH OFFSET AS user_id "
        "JOIN orders o USING (user_id)",
        "SELECT n FROM orders o, UNNEST(GENERATE_ARRAY(o.user_id, o.user_id)) AS n",
        # Hidden behind another column in a union.
        "SELECT 0 AS x FROM orders UNION ALL SELECT user_id FROM orders",
        "SELECT x FROM (SELECT 0 AS x UNION ALL SELECT user_id FROM orders)",
        "SELECT 0 UNION ALL SELECT user_id FROM orders",
    ],
)
@pytest.mark.parametrize("user", [CEO, SAM], ids=["ceo", "manager"])
def test_raw_customer_ids_cannot_be_smuggled_out(sql: str, user: User) -> None:
    rejected(sql, user)


def test_ids_stay_flagged_through_a_union() -> None:
    query = check("SELECT x FROM (SELECT user_id AS x FROM orders UNION ALL SELECT id FROM users)")

    assert query.columns[0].pseudonymize


@pytest.mark.parametrize(
    "sql",
    [
        # Customers who came back, bought-together, cohorts: what this path is for.
        "WITH firsts AS (SELECT user_id, MIN(created_at) AS first_at FROM orders GROUP BY user_id) "
        "SELECT DATE_TRUNC(DATE(f.first_at), MONTH) AS cohort, COUNT(DISTINCT o.user_id) AS n "
        "FROM firsts f JOIN orders o ON o.user_id = f.user_id GROUP BY 1",
        "SELECT COUNT(DISTINCT user_id) AS n FROM orders WHERE user_id NOT IN "
        "(SELECT user_id FROM orders WHERE status = 'Returned')",
        "SELECT COUNT(DISTINCT IF(status = 'Complete', user_id, NULL)) AS n FROM orders",
        "SELECT COUNT(DISTINCT CASE WHEN status = 'Complete' THEN user_id END) AS n FROM orders",
        "SELECT COUNT(*) AS n FROM orders JOIN order_items USING (user_id)",
        "SELECT user_id, COUNT(*) AS n FROM orders WHERE user_id IS NOT NULL "
        "GROUP BY user_id ORDER BY n DESC, user_id LIMIT 5",
        "WITH spend AS (SELECT user_id, SUM(sale_price) AS spend FROM order_items GROUP BY 1) "
        "SELECT AVG(spend.spend) AS average FROM spend",
        # Listing the last 12 months, so quiet ones still show up.
        "WITH months AS (SELECT DATE_TRUNC(DATE_SUB(CURRENT_DATE(), INTERVAL n MONTH), MONTH) "
        "AS month FROM UNNEST(GENERATE_ARRAY(1, 12)) AS n) "
        "SELECT m.month, COUNT(DISTINCT o.user_id) AS customers FROM months m "
        "LEFT JOIN orders o ON DATE_TRUNC(DATE(o.created_at), MONTH) = m.month GROUP BY m.month",
        "SELECT COUNT(*) AS n FROM users u WHERE EXISTS "
        "(SELECT 1 FROM orders o WHERE o.user_id = u.id)",
    ],
)
@pytest.mark.parametrize("user", [CEO, SAM], ids=["ceo", "manager"])
def test_ordinary_customer_analysis_still_works(sql: str, user: User) -> None:
    check(sql, user)


def test_joining_on_pii_with_using_is_refused() -> None:
    with pytest.raises(PrivacyViolationError):
        check("SELECT COUNT(*) AS n FROM users a JOIN users b USING (email)")


def test_a_cte_cannot_take_the_name_of_a_real_table() -> None:
    # It would skip the brand scope and then fail in BigQuery anyway.
    sql = "WITH orders AS (SELECT order_id FROM orders) SELECT COUNT(*) AS n FROM orders"

    assert "different name" in rejected(sql, SAM)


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


# --- The Golden Bucket ---

# These break results down by demographics, which query_metrics answers directly.
ANSWERED_BY_QUERY_METRICS = {"trio_state_spend_comparison", "trio_traffic_source_order_value"}


@pytest.mark.parametrize(
    "trio",
    [
        t
        for t in load_trios(CONFIG.parent / "golden" / "trios")
        if t.id not in ANSWERED_BY_QUERY_METRICS
    ],
    ids=lambda t: t.id,
)
def test_the_model_is_never_taught_sql_it_is_not_allowed_to_run(trio: Trio) -> None:
    # It copies the examples closely, so a forbidden one means a failed answer.
    check(trio.sql, SAM)
