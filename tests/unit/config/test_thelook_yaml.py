"""Quick sanity checks on the semantic config file itself.

The full validation (every metric's tables exist, no circular metrics, joins
connect) happens when the file is loaded into a SemanticModel. These tests just
catch the obvious mistakes early and lock in a few things we rely on.
"""

from pathlib import Path
from typing import Any

import pytest
import yaml

CONFIG = Path(__file__).parents[3] / "config" / "semantic" / "thelook.yaml"

PII_COLUMNS = {
    "first_name",
    "last_name",
    "email",
    "street_address",
    "postal_code",
    "latitude",
    "longitude",
    "user_geom",
}


@pytest.fixture(scope="module")
def model() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(CONFIG.read_text())
    return loaded


def test_has_all_sections(model: dict[str, Any]) -> None:
    assert set(model) == {"entities", "joins", "dimensions", "metrics", "security"}


def test_covers_the_four_required_tables(model: dict[str, Any]) -> None:
    assert set(model["entities"]) == {"orders", "order_items", "products", "users"}


def test_no_dimension_exposes_personal_data(model: dict[str, Any]) -> None:
    for name, spec in model["dimensions"].items():
        column = name.split(".", 1)[1]
        expression = (spec or {}).get("sql", "")
        assert column not in PII_COLUMNS, name
        assert not any(pii in expression for pii in PII_COLUMNS), name


def test_brand_scope_and_person_key_are_set(model: dict[str, Any]) -> None:
    assert model["security"]["scope_dimension"] == "products.brand"
    assert model["security"]["person_key"] == "order_items.user_id"


def test_revenue_excludes_cancelled_and_returned_items(model: dict[str, Any]) -> None:
    revenue = model["metrics"]["revenue"]

    assert "Cancelled" in revenue["filter"]
    assert "Returned" in revenue["filter"]


def test_every_metric_and_dimension_is_described(model: dict[str, Any]) -> None:
    # The model reads these descriptions to pick the right item, so none can be missing.
    for section in ("metrics", "dimensions"):
        for name, spec in model[section].items():
            assert (spec or {}).get("description"), f"{section}.{name} has no description"
