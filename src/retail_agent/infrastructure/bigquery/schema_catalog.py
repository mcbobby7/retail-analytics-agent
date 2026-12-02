"""Table schemas for the model, read from BigQuery once and cached on disk.

The model needs to know the columns to write fallback SQL. Asking BigQuery on
every question would be slow and pointless (the public dataset hardly ever
changes), so the schema is saved to a JSON file and reused for a week.

PII columns are left out completely. The model can't misuse a column it
doesn't know exists, and it saves tokens too. Demographic and customer-id
columns are kept but labelled, so the model knows how it's allowed to use them.

If BigQuery can't be reached and there's an old cache, the old cache is used.
A schema that's a bit out of date is far better than no answer.
"""

import json
import logging
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from retail_agent.domain.analytics.schema import ColumnInfo, TableSchema
from retail_agent.domain.analytics.semantic import ColumnRef
from retail_agent.domain.privacy import PrivacyPolicy, Sensitivity
from retail_agent.shared.errors import ExternalServiceError

logger = logging.getLogger(__name__)

FetchSchema = Callable[[str], list[dict[str, Any]]]
DEFAULT_MAX_AGE = timedelta(days=7)
CACHE_VERSION = 1


class SchemaCatalog:
    def __init__(
        self,
        fetch: FetchSchema,
        tables: Iterable[str],
        policy: PrivacyPolicy,
        cache_path: Path,
        *,
        max_age: timedelta = DEFAULT_MAX_AGE,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._fetch = fetch
        self._tables = tuple(sorted(tables))
        self._policy = policy
        self._cache_path = cache_path
        self._max_age = max_age
        self._now = now
        self._loaded: tuple[TableSchema, ...] | None = None

    def tables(self) -> tuple[TableSchema, ...]:
        if self._loaded is None:
            raw = self._raw_schemas()
            self._loaded = tuple(self._safe_view(name, raw[name]) for name in self._tables)
        return self._loaded

    def describe(self) -> str:
        return "\n\n".join(t.describe() for t in self.tables())

    # --- Cache ---

    def _raw_schemas(self) -> dict[str, list[dict[str, Any]]]:
        cached = self._read_cache()
        if cached and self._is_fresh(cached):
            return dict(cached["tables"])
        try:
            fresh = {name: self._fetch(name) for name in self._tables}
        except Exception as error:
            if cached:
                logger.warning("Couldn't refresh the schema, using the cached copy: %s", error)
                return dict(cached["tables"])
            raise ExternalServiceError("bigquery", f"schema fetch failed: {error}") from error
        self._write_cache(fresh)
        return fresh

    def _read_cache(self) -> dict[str, Any] | None:
        try:
            data = json.loads(self._cache_path.read_text())
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or data.get("version") != CACHE_VERSION:
            return None
        if set(data.get("tables", {})) != set(self._tables):
            return None  # a different table list means it's from another setup
        return data

    def _is_fresh(self, cached: dict[str, Any]) -> bool:
        try:
            fetched_at = datetime.fromisoformat(cached["fetched_at"])
        except (KeyError, ValueError):
            return False
        return self._now() - fetched_at < self._max_age

    def _write_cache(self, tables: dict[str, list[dict[str, Any]]]) -> None:
        payload = {
            "version": CACHE_VERSION,
            "fetched_at": self._now().isoformat(),
            "tables": tables,
        }
        try:
            self._cache_path.parent.mkdir(parents=True, exist_ok=True)
            self._cache_path.write_text(json.dumps(payload, indent=2))
        except OSError as error:
            # Not being able to cache is a slowdown, not a failure.
            logger.warning("Couldn't write the schema cache: %s", error)

    # --- Privacy ---

    def _safe_view(self, table: str, fields: list[dict[str, Any]]) -> TableSchema:
        columns = []
        for field in fields:
            name = str(field["name"])
            sensitivity = self._policy.sensitivity(ColumnRef(table, name))
            if sensitivity is Sensitivity.PII:
                continue
            columns.append(
                ColumnInfo(
                    name=name,
                    type=str(field.get("type", "")),
                    description=str(field.get("description") or ""),
                    sensitivity=sensitivity,
                )
            )
        return TableSchema(table, tuple(columns))
