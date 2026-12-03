"""The schema catalog: what the model learns about the tables, and the cache."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from retail_agent.domain.privacy import PrivacyPolicy, Sensitivity
from retail_agent.infrastructure.bigquery.schema_catalog import SchemaCatalog
from retail_agent.shared.errors import ExternalServiceError

POLICY = PrivacyPolicy.from_names(
    pii=["users.email"],
    aggregate_only=["users.country"],
    pseudonymize=["users.id"],
)
SCHEMAS: dict[str, list[dict[str, Any]]] = {
    "users": [
        {"name": "id", "type": "INTEGER", "mode": "NULLABLE", "description": ""},
        {"name": "email", "type": "STRING", "mode": "NULLABLE", "description": ""},
        {"name": "country", "type": "STRING", "mode": "NULLABLE", "description": "Where they live"},
    ],
    "products": [{"name": "brand", "type": "STRING", "mode": "NULLABLE", "description": None}],
}
NOW = datetime(2026, 12, 2, tzinfo=UTC)


class FakeFetch:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[str] = []
        self.fail = fail

    def __call__(self, table: str) -> list[dict[str, Any]]:
        self.calls.append(table)
        if self.fail:
            raise RuntimeError("no network")
        return SCHEMAS[table]


def catalog(fetch: FakeFetch, cache: Path, now: datetime = NOW) -> SchemaCatalog:
    return SchemaCatalog(fetch, SCHEMAS, POLICY, cache, now=lambda: now)


def test_pii_columns_are_left_out_entirely(tmp_path: Path) -> None:
    users = catalog(FakeFetch(), tmp_path / "s.json").tables()[1]

    assert users.name == "users"
    assert [c.name for c in users.columns] == ["id", "country"]


def test_sensitive_columns_are_labelled_for_the_model(tmp_path: Path) -> None:
    c = catalog(FakeFetch(), tmp_path / "s.json")
    users = c.tables()[1]

    assert users.columns[0].sensitivity is Sensitivity.PSEUDONYMIZE
    assert users.columns[1].sensitivity is Sensitivity.AGGREGATE_ONLY
    text = c.describe()
    assert "id INTEGER [customer id, shown as a pseudonym]" in text
    assert "country STRING [not in run_sql, use query_metrics] - Where they live" in text
    assert "email" not in text


def test_the_schema_is_fetched_once_and_then_cached(tmp_path: Path) -> None:
    fetch = FakeFetch()
    cache = tmp_path / "data" / "s.json"

    catalog(fetch, cache).tables()
    catalog(fetch, cache).tables()

    assert sorted(fetch.calls) == ["products", "users"]
    assert json.loads(cache.read_text())["fetched_at"] == NOW.isoformat()


def test_an_old_cache_is_refreshed(tmp_path: Path) -> None:
    fetch = FakeFetch()
    cache = tmp_path / "s.json"
    catalog(fetch, cache).tables()

    catalog(fetch, cache, now=NOW + timedelta(days=8)).tables()

    assert len(fetch.calls) == 4


def test_an_old_cache_is_used_when_bigquery_is_unreachable(tmp_path: Path) -> None:
    cache = tmp_path / "s.json"
    catalog(FakeFetch(), cache).tables()

    tables = catalog(FakeFetch(fail=True), cache, now=NOW + timedelta(days=30)).tables()

    assert [t.name for t in tables] == ["products", "users"]


def test_no_cache_and_no_bigquery_is_a_service_error(tmp_path: Path) -> None:
    with pytest.raises(ExternalServiceError):
        catalog(FakeFetch(fail=True), tmp_path / "s.json").tables()


def test_a_broken_cache_file_is_ignored(tmp_path: Path) -> None:
    cache = tmp_path / "s.json"
    cache.write_text("{not json")
    fetch = FakeFetch()

    catalog(fetch, cache).tables()

    assert len(fetch.calls) == 2
