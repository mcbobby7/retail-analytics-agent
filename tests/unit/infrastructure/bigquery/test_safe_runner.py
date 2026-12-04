"""SafeQueryRunner against a fake BigQuery client, so no credentials are needed."""

import os
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from google.api_core import exceptions as google_errors
from google.cloud import bigquery

from retail_agent.domain.analytics import QueryParameter, SqlQuery
from retail_agent.domain.analytics.sql import QueryResult
from retail_agent.infrastructure.bigquery import safe_runner
from retail_agent.infrastructure.bigquery.safe_runner import (
    SafeQueryRunner,
    connect_bigquery,
    describe_parameters,
)
from retail_agent.shared.errors import ConfigurationError, ExternalServiceError, QueryRejectedError
from retail_agent.shared.settings import Settings

GIB = 1024**3


@dataclass
class FakeRow:
    data: dict[str, Any]

    def values(self) -> tuple[Any, ...]:
        return tuple(self.data.values())


class FakeRows(list[FakeRow]):
    def __init__(self, rows: list[dict[str, Any]], names: list[str]) -> None:
        super().__init__(FakeRow(r) for r in rows)
        self.schema = [bigquery.SchemaField(n, "STRING") for n in names]


@dataclass
class FakeJob:
    total_bytes_processed: int
    rows: list[dict[str, Any]] = field(default_factory=list)
    fail_with: Exception | None = None
    job_id: str = "job_123"
    result_calls: list[dict[str, Any]] = field(default_factory=list)

    def result(self, *, timeout: float, max_results: int) -> FakeRows:
        self.result_calls.append({"timeout": timeout, "max_results": max_results})
        if self.fail_with:
            raise self.fail_with
        names = list(self.rows[0]) if self.rows else ["revenue"]
        return FakeRows(self.rows[:max_results], names)


@dataclass
class FakeClient:
    estimate: int = 1000
    rows: list[dict[str, Any]] = field(default_factory=list)
    dry_run_error: Exception | None = None
    run_error: Exception | None = None
    configs: list[bigquery.QueryJobConfig] = field(default_factory=list)
    jobs: list[FakeJob] = field(default_factory=list)

    def query(self, sql: str, *, job_config: bigquery.QueryJobConfig) -> FakeJob:
        self.configs.append(job_config)
        if job_config.dry_run:
            if self.dry_run_error:
                raise self.dry_run_error
            return FakeJob(self.estimate)
        job = FakeJob(self.estimate, self.rows, self.run_error)
        self.jobs.append(job)
        return job


def runner(client: FakeClient, *, max_rows: int = 100) -> SafeQueryRunner:
    return SafeQueryRunner(
        client,  # type: ignore[arg-type]
        max_bytes_billed=GIB,
        timeout_seconds=30,
        max_rows=max_rows,
    )


QUERY = SqlQuery(
    "SELECT SUM(sale_price) AS revenue FROM t WHERE brand IN UNNEST(@scope_brands)",
    parameters=(
        QueryParameter("scope_brands", "STRING", ("Levi's",), is_array=True),
        QueryParameter("p0", "INT64", 5),
    ),
)


# --- The happy path ---


def test_runs_a_dry_run_then_the_real_query() -> None:
    client = FakeClient(rows=[{"revenue": Decimal("123.45")}])

    result = runner(client).run(QUERY)

    assert [bool(c.dry_run) for c in client.configs] == [True, False]
    assert result == QueryResult(
        columns=("revenue",), rows=((123.45,),), bytes_processed=1000, job_id="job_123"
    )


def test_the_real_run_has_a_billing_cap_and_timeout() -> None:
    client = FakeClient()

    runner(client).run(QUERY)

    real = client.configs[1]
    assert real.maximum_bytes_billed == GIB
    assert int(real.job_timeout_ms) == 30_000
    assert client.jobs[0].result_calls == [{"timeout": 30, "max_results": 101}]


def test_values_are_sent_as_query_parameters() -> None:
    client = FakeClient()

    runner(client).run(QUERY)

    params = client.configs[1].query_parameters
    assert params[0] == bigquery.ArrayQueryParameter("scope_brands", "STRING", ["Levi's"])
    assert params[1] == bigquery.ScalarQueryParameter("p0", "INT64", 5)


def test_dates_and_decimals_become_plain_values() -> None:
    client = FakeClient(
        rows=[{"day": date(2026, 1, 5), "at": datetime(2026, 1, 5, 9, 30), "x": Decimal("2")}]
    )

    result = runner(client).run(QUERY)

    assert result.rows == (("2026-01-05", "2026-01-05T09:30:00", 2.0),)


# --- Caps ---


def test_queries_over_the_byte_cap_are_refused_before_running() -> None:
    client = FakeClient(estimate=3 * GIB)

    with pytest.raises(QueryRejectedError) as caught:
        runner(client).run(QUERY)

    assert len(client.configs) == 1  # only the dry run happened
    assert "3.0 GB" in caught.value.user_message
    assert "1.0 GB limit" in caught.value.user_message


def test_rows_over_the_cap_are_cut_and_flagged() -> None:
    client = FakeClient(rows=[{"n": i} for i in range(10)])

    result = runner(client, max_rows=3).run(QUERY)

    assert result.row_count == 3
    assert result.truncated


def test_exactly_the_cap_is_not_flagged_as_truncated() -> None:
    client = FakeClient(rows=[{"n": i} for i in range(3)])

    assert not runner(client, max_rows=3).run(QUERY).truncated


# --- Errors ---


def test_sql_mistakes_come_back_as_rejected_queries_with_the_detail() -> None:
    client = FakeClient(dry_run_error=google_errors.BadRequest("Unrecognized name: revnue"))

    with pytest.raises(QueryRejectedError, match="revnue") as caught:
        runner(client).run(QUERY)

    assert not caught.value.retryable


def test_hitting_the_billing_cap_gets_a_clear_message() -> None:
    client = FakeClient(
        run_error=google_errors.BadRequest("Query exceeded limit for bytes billed: 1073741824.")
    )

    with pytest.raises(QueryRejectedError) as caught:
        runner(client).run(QUERY)

    assert "more data than I'm allowed" in caught.value.user_message


@pytest.mark.parametrize(
    "error",
    [
        google_errors.TooManyRequests("slow down"),
        google_errors.ServiceUnavailable("try later"),
        google_errors.InternalServerError("oops"),
        google_errors.DeadlineExceeded("too slow"),
        TimeoutError("timed out"),
    ],
)
def test_temporary_problems_are_marked_retryable(error: Exception) -> None:
    client = FakeClient(run_error=error)

    with pytest.raises(ExternalServiceError) as caught:
        runner(client).run(QUERY)

    assert caught.value.retryable


def test_permission_problems_are_not_retryable_and_explain_themselves() -> None:
    client = FakeClient(dry_run_error=google_errors.Forbidden("Access Denied"))

    with pytest.raises(ExternalServiceError) as caught:
        runner(client).run(QUERY)

    assert not caught.value.retryable
    assert "permission" in caught.value.user_message


def test_unknown_errors_are_not_retried() -> None:
    client = FakeClient(run_error=ValueError("weird"))

    with pytest.raises(ExternalServiceError) as caught:
        runner(client).run(QUERY)

    assert not caught.value.retryable


# --- Small helpers ---


def test_parameter_descriptions_never_include_values() -> None:
    assert describe_parameters(QUERY.parameters) == ["@scope_brands:STRING[]", "@p0:INT64"]


def test_query_result_rejects_ragged_rows() -> None:
    with pytest.raises(ValueError, match="one value per column"):
        QueryResult(columns=("a", "b"), rows=((1,),))


def test_query_result_as_dicts() -> None:
    result = QueryResult(columns=("brand", "revenue"), rows=(("Levi's", 10.0),))

    assert result.as_dicts() == [{"brand": "Levi's", "revenue": 10.0}]
    assert not result.is_empty


def test_placeholder_project_id_is_a_setup_error_not_a_bigquery_one() -> None:
    settings = Settings(
        _env_file=None, gemini_api_key="k", google_cloud_project="your-gcp-project-id"
    )

    with pytest.raises(ConfigurationError) as caught:
        connect_bigquery(settings)

    assert "your-gcp-project-id" in caught.value.user_message
    assert ".env" in caught.value.user_message


KEY_FILE = "GOOGLE_APPLICATION_CREDENTIALS"


def test_the_key_file_in_dotenv_reaches_googles_library(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(KEY_FILE, "")  # so it's put back afterwards
    monkeypatch.delenv(KEY_FILE)
    key = tmp_path / "key.json"
    key.write_text("{}")
    dotenv = tmp_path / ".env"
    dotenv.write_text(f"{KEY_FILE}={key}\n")
    seen: list[str | None] = []
    monkeypatch.setattr(
        safe_runner, "BigQueryRunner", lambda **_: seen.append(os.environ.get(KEY_FILE))
    )

    connect_bigquery(Settings(_env_file=dotenv))

    assert seen == [str(key)]


def test_a_missing_key_file_says_so(tmp_path: Path) -> None:
    missing = tmp_path / "nope.json"

    with pytest.raises(ConfigurationError) as caught:
        connect_bigquery(Settings(_env_file=None, google_application_credentials=missing))

    assert str(missing) in caught.value.user_message


def test_blank_google_settings_count_as_not_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    monkeypatch.delenv(KEY_FILE, raising=False)
    dotenv = tmp_path / ".env"
    dotenv.write_text(f"GOOGLE_CLOUD_PROJECT=\n{KEY_FILE}=\n")

    settings = Settings(_env_file=dotenv)

    assert settings.google_cloud_project is None
    assert settings.google_application_credentials is None
