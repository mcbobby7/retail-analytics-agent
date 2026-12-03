"""Checks our config and query paths against the real thelook dataset.

Most of these are dry runs, which BigQuery doesn't charge for. They catch
things unit tests can't, like a column name in the semantic YAML that doesn't
exist in the real table.
"""

from datetime import date
from pathlib import Path

import pytest

from retail_agent.domain.access import User
from retail_agent.domain.analytics import QuerySpec
from retail_agent.domain.analytics.query import TimeWindow
from retail_agent.domain.analytics.semantic import DimensionKind, TimeGrain
from retail_agent.infrastructure.bigquery.bq_client import BigQueryRunner
from retail_agent.infrastructure.bigquery.safe_runner import SafeQueryRunner
from retail_agent.infrastructure.bigquery.schema_catalog import SchemaCatalog
from retail_agent.infrastructure.privacy.policy_loader import load_privacy_policy
from retail_agent.infrastructure.semantic.compiler import SemanticCompiler
from retail_agent.infrastructure.semantic.yaml_loader import load_semantic_model
from retail_agent.infrastructure.sql.validator import FallbackSqlValidator
from retail_agent.shared.settings import Settings

pytestmark = pytest.mark.integration

CONFIG = Path(__file__).parents[2] / "config"

MODEL = load_semantic_model(CONFIG / "semantic" / "thelook.yaml")
PRIVACY = load_privacy_policy(CONFIG / "privacy.yaml")
TODAY = date(2026, 12, 2)
CEO = User.ceo("ceo", "Dana")
MANAGER = User.manager("mgr", "Sam", ["Levi's", "Calvin Klein"])
DATASET = "bigquery-public-data.thelook_ecommerce"
COMPILER = SemanticCompiler(MODEL, PRIVACY, DATASET)

# Each pairs a metric with a dimension that's allowed alongside it. Dates are
# grouped through the time window instead, so they're tested separately.
SAFE_DIMENSIONS = sorted(
    name
    for name, dim in MODEL.dimensions.items()
    if name != "order_items.user_id" and dim.kind is not DimensionKind.TIME
)
DATE_DIMENSIONS = sorted(
    name for name, dim in MODEL.dimensions.items() if dim.kind is DimensionKind.TIME
)


@pytest.mark.parametrize("metric", sorted(MODEL.metrics))
def test_every_metric_compiles_to_valid_bigquery_sql(bq: SafeQueryRunner, metric: str) -> None:
    query = COMPILER.compile(QuerySpec(metrics=(metric,)), user=MANAGER, today=TODAY)

    assert bq.estimate_bytes(query) > 0


@pytest.mark.parametrize("dimension", SAFE_DIMENSIONS)
def test_every_dimension_compiles_to_valid_bigquery_sql(
    bq: SafeQueryRunner, dimension: str
) -> None:
    spec = QuerySpec(metrics=("revenue",), dimensions=(dimension,))
    query = COMPILER.compile(spec, user=CEO, today=TODAY)

    assert bq.estimate_bytes(query) > 0


@pytest.mark.parametrize("dimension", DATE_DIMENSIONS)
def test_every_date_dimension_groups_by_month(bq: SafeQueryRunner, dimension: str) -> None:
    window = TimeWindow(dimension=dimension, grain=TimeGrain.MONTH)
    query = COMPILER.compile(QuerySpec(metrics=("revenue",), time=window), user=CEO, today=TODAY)

    assert bq.estimate_bytes(query) > 0


def test_revenue_by_category_returns_real_rows(bq: SafeQueryRunner) -> None:
    spec = QuerySpec(metrics=("revenue", "orders_count"), dimensions=("products.category",))

    result = bq.run(COMPILER.compile(spec, user=CEO, today=TODAY))

    assert result.columns[0] == "category"
    assert result.row_count > 5
    assert not result.truncated


def test_demographic_breakdown_with_small_group_hiding_runs(bq: SafeQueryRunner) -> None:
    spec = QuerySpec(metrics=("revenue",), dimensions=("users.state",), limit=20)

    result = bq.run(COMPILER.compile(spec, user=MANAGER, today=TODAY))

    assert result.row_count > 0


def test_scoped_fallback_sql_runs(bq: SafeQueryRunner, settings: Settings) -> None:
    validator = FallbackSqlValidator(PRIVACY, settings.bq_dataset, frozenset(MODEL.entities))
    query = validator.validate(
        "SELECT p.brand, COUNT(DISTINCT o.order_id) AS orders "
        "FROM orders o JOIN order_items oi ON oi.order_id = o.order_id "
        "JOIN products p ON p.id = oi.product_id GROUP BY 1",
        user=MANAGER,
    )

    result = bq.run(query)

    brands = {row[0] for row in result.rows}
    assert brands <= {"Levi's", "Calvin Klein"}


def test_schema_catalog_reads_the_real_tables(
    bq: SafeQueryRunner, settings: Settings, tmp_path: Path
) -> None:
    runner = BigQueryRunner(
        project_id=settings.google_cloud_project, dataset_id=settings.bq_dataset
    )
    catalog = SchemaCatalog(runner.get_table_schema, MODEL.entities, PRIVACY, tmp_path / "s.json")

    text = catalog.describe()

    assert "sale_price" in text
    assert "email" not in text
