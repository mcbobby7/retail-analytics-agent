from pathlib import Path

import pytest

from retail_agent.domain.analytics import DimensionKind, MetricKind, TimeGrain
from retail_agent.infrastructure.semantic.yaml_loader import load_semantic_model
from retail_agent.shared.errors import ConfigurationError

THELOOK = Path(__file__).parents[4] / "config" / "semantic" / "thelook.yaml"


def test_loads_the_real_thelook_model() -> None:
    model = load_semantic_model(THELOOK)

    assert set(model.entities) == {"order_items", "orders", "products", "users"}
    assert model.scope_dimension == "products.brand"
    assert str(model.person_key) == "order_items.user_id"


def test_simple_metric_entities_are_worked_out_from_the_sql() -> None:
    model = load_semantic_model(THELOOK)

    assert model.metric("revenue").entities == {"order_items"}
    assert model.metric("gross_margin").entities == {"order_items", "products"}


def test_derived_metrics_are_recognised() -> None:
    model = load_semantic_model(THELOOK)
    aov = model.metric("avg_order_value")

    assert aov.kind is MetricKind.DERIVED
    assert aov.depends_on == {"revenue", "orders_count"}
    assert model.metric_entities("margin_pct") == {"order_items", "products"}


def test_time_dimensions_and_custom_expressions() -> None:
    model = load_semantic_model(THELOOK)

    created = model.dimension("order_items.created_at")
    assert created.kind is DimensionKind.TIME
    assert created.supports(TimeGrain.QUARTER)
    assert model.dimension("users.age_group").expression.startswith("CASE")
    assert model.dimension("products.brand").expression == "products.brand"


# --- Broken files fail at startup with a clear error ---


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "model.yaml"
    path.write_text(text)
    return path


VALID = """
entities:
  order_items: {table: order_items, key: id}
  products: {table: products, key: id}
joins:
  - [order_items.product_id, products.id]
dimensions:
  products.brand:
metrics:
  revenue:
    sql: SUM(order_items.sale_price)
security:
  scope_dimension: products.brand
  person_key: order_items.user_id
"""


def test_minimal_valid_file_loads(tmp_path: Path) -> None:
    model = load_semantic_model(write(tmp_path, VALID))

    assert set(model.metrics) == {"revenue"}


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="not found"):
        load_semantic_model(tmp_path / "nope.yaml")


def test_invalid_yaml(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="isn't valid YAML"):
        load_semantic_model(write(tmp_path, "entities: [unclosed"))


def test_unknown_top_level_key_is_caught(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="wrong structure"):
        load_semantic_model(write(tmp_path, VALID + "\nmetricz: {}\n"))


def test_join_needs_exactly_two_sides(tmp_path: Path) -> None:
    text = VALID.replace("[order_items.product_id, products.id]", "[order_items.product_id]")

    with pytest.raises(ConfigurationError, match="wrong structure"):
        load_semantic_model(write(tmp_path, text))


def test_meaning_errors_name_the_file(tmp_path: Path) -> None:
    text = VALID.replace("scope_dimension: products.brand", "scope_dimension: products.colour")

    with pytest.raises(ConfigurationError, match=r"model\.yaml: Scope dimension"):
        load_semantic_model(write(tmp_path, text))


def test_metric_with_no_known_table_is_rejected(tmp_path: Path) -> None:
    text = VALID.replace("SUM(order_items.sale_price)", "SUM(inventory.qty)")

    with pytest.raises(ConfigurationError, match="which entities"):
        load_semantic_model(write(tmp_path, text))
