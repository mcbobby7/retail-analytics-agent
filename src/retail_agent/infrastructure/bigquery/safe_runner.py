"""Runs queries on BigQuery with the guard rails the provided client doesn't have.

The provided ``BigQueryRunner`` handles credentials and the connection, and we
reuse its client. On top of it this adds:

- **A dry run first.** BigQuery reports how many bytes the query would scan
  without running it (and without charging). Anything over the cap is refused
  before it costs anything.
- **A hard billing cap** on the real run too (``maximum_bytes_billed``), in case
  the estimate was off.
- **A timeout** and **a row cap**, so a runaway query can't hang the chat or
  flood the model's context.
- **Query parameters** for every value, never string formatting.
- **Friendly errors.** BigQuery failures become our own error types with a
  message an executive can read, and a ``retryable`` flag the agent uses to
  decide whether trying again could help.
"""

import base64
import logging
import os
from collections.abc import Iterable
from datetime import date, datetime, time
from decimal import Decimal

from google.api_core import exceptions as google_errors
from google.auth.exceptions import DefaultCredentialsError
from google.cloud import bigquery

from retail_agent.domain.analytics import QueryParameter, SqlQuery
from retail_agent.domain.analytics.sql import CellValue, QueryResult
from retail_agent.infrastructure.bigquery.bq_client import BigQueryRunner
from retail_agent.shared.errors import ConfigurationError, ExternalServiceError, QueryRejectedError
from retail_agent.shared.settings import Settings

logger = logging.getLogger(__name__)

SERVICE = "bigquery"
_BYTES_LIMIT_MARKERS = ("bytesbilledlimitexceeded", "exceeded limit for bytes billed")
_TRANSIENT = (
    google_errors.TooManyRequests,
    google_errors.ServiceUnavailable,
    google_errors.InternalServerError,
    google_errors.BadGateway,
    google_errors.GatewayTimeout,
    google_errors.DeadlineExceeded,
    google_errors.RetryError,
    TimeoutError,
    ConnectionError,
)


def _gigabytes(n: int) -> str:
    return f"{n / 1024**3:.1f} GB"


def _to_bq_parameter(
    p: QueryParameter,
) -> bigquery.ScalarQueryParameter | bigquery.ArrayQueryParameter:
    if p.is_array:
        assert isinstance(p.value, tuple)
        return bigquery.ArrayQueryParameter(p.name, p.type, list(p.value))
    assert not isinstance(p.value, tuple)
    return bigquery.ScalarQueryParameter(p.name, p.type, p.value)


def _plain(value: object) -> CellValue:
    """Turn whatever BigQuery returns into a simple JSON-friendly value."""
    if value is None or isinstance(value, str | bool | int | float):
        return value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, bytes):
        return base64.b64encode(value).decode("ascii")
    return str(value)


def _use_key_file(settings: Settings) -> None:
    """Google's library only looks for the key file in the environment, not in .env."""
    if settings.google_application_credentials is None:
        return
    path = settings.google_application_credentials.expanduser()
    if not path.is_file():
        raise ConfigurationError(
            f"GOOGLE_APPLICATION_CREDENTIALS points to a missing file: {path}",
            user_message=(
                f"GOOGLE_APPLICATION_CREDENTIALS points to {path}, but there's no file there. "
                "Fix the path, or remove it to use your gcloud login."
            ),
        )
    os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = str(path)


def connect_bigquery(settings: Settings) -> BigQueryRunner:
    """Create the provided client, turning missing credentials into a clear setup error."""
    project = settings.google_cloud_project
    if project and project.startswith("your-"):
        # Left over from copying the example .env. BigQuery's own error for this
        # ("ProjectId must be non-empty") doesn't point at the real problem.
        raise ConfigurationError(
            f"GOOGLE_CLOUD_PROJECT is still the placeholder {project!r}",
            user_message=(
                f"GOOGLE_CLOUD_PROJECT in .env is still the example value ({project}). "
                "Put your own project ID there, or leave it empty to use the gcloud default."
            ),
        )
    _use_key_file(settings)
    try:
        return BigQueryRunner(
            project_id=settings.google_cloud_project, dataset_id=settings.bq_dataset
        )
    except (DefaultCredentialsError, OSError) as error:
        # OSError covers "credentials found but no project set".
        raise ConfigurationError(
            f"can't connect to BigQuery: {error}",
            user_message=(
                "I can't reach BigQuery because Google Cloud isn't set up yet. Run "
                "`gcloud auth application-default login`, and set GOOGLE_CLOUD_PROJECT "
                "in .env if you have more than one project."
            ),
        ) from error


class SafeQueryRunner:
    def __init__(
        self,
        client: bigquery.Client,
        *,
        max_bytes_billed: int,
        timeout_seconds: float,
        max_rows: int,
    ) -> None:
        self._client = client
        self._max_bytes = max_bytes_billed
        self._timeout = timeout_seconds
        self._max_rows = max_rows

    @classmethod
    def from_settings(cls, settings: Settings) -> "SafeQueryRunner":
        return cls.wrap(connect_bigquery(settings), settings)

    @classmethod
    def wrap(cls, runner: BigQueryRunner, settings: Settings) -> "SafeQueryRunner":
        return cls(
            runner.client,
            max_bytes_billed=settings.bq_max_bytes_billed,
            timeout_seconds=settings.bq_timeout_seconds,
            max_rows=settings.bq_max_rows,
        )

    def _config(self, query: SqlQuery, *, dry_run: bool) -> bigquery.QueryJobConfig:
        config = bigquery.QueryJobConfig(
            query_parameters=[_to_bq_parameter(p) for p in query.parameters],
            labels={"app": "retail-analytics-agent"},
        )
        if dry_run:
            config.dry_run = True
            config.use_query_cache = False
        else:
            config.maximum_bytes_billed = self._max_bytes
            config.job_timeout_ms = int(self._timeout * 1000)
        return config

    def estimate_bytes(self, query: SqlQuery) -> int:
        """How much data the query would scan. Free: nothing actually runs."""
        try:
            job = self._client.query(query.sql, job_config=self._config(query, dry_run=True))
        except Exception as error:
            raise self._translate(error) from error
        return int(job.total_bytes_processed or 0)

    def run(self, query: SqlQuery) -> QueryResult:
        estimate = self.estimate_bytes(query)
        if estimate > self._max_bytes:
            raise QueryRejectedError(
                f"dry run estimated {estimate} bytes, cap is {self._max_bytes}",
                user_message=(
                    f"That would scan about {_gigabytes(estimate)} of data, over the "
                    f"{_gigabytes(self._max_bytes)} limit. Try a shorter date range or "
                    "fewer breakdowns."
                ),
            )

        try:
            job = self._client.query(query.sql, job_config=self._config(query, dry_run=False))
            rows = job.result(timeout=self._timeout, max_results=self._max_rows + 1)
            columns = tuple(field.name for field in rows.schema)
            values = [tuple(_plain(v) for v in row.values()) for row in rows]
        except Exception as error:
            raise self._translate(error) from error

        truncated = len(values) > self._max_rows
        result = QueryResult(
            columns=columns,
            rows=tuple(values[: self._max_rows]),
            bytes_processed=int(job.total_bytes_processed or estimate),
            truncated=truncated,
            job_id=job.job_id or "",
        )
        logger.info(
            "bigquery query finished",
            extra={
                "job_id": result.job_id,
                "rows": result.row_count,
                "bytes": result.bytes_processed,
                "truncated": truncated,
            },
        )
        return result

    @staticmethod
    def _translate(error: Exception) -> Exception:
        message = str(error)
        if isinstance(error, google_errors.BadRequest):
            if any(marker in message.lower() for marker in _BYTES_LIMIT_MARKERS):
                return QueryRejectedError(
                    message,
                    user_message=(
                        "That query would process more data than I'm allowed to. "
                        "Try a shorter date range or fewer breakdowns."
                    ),
                )
            # Usually a mistake in the SQL. The detail goes back to the model to fix it.
            return QueryRejectedError(message)
        if isinstance(error, google_errors.Forbidden | google_errors.Unauthorized):
            return ExternalServiceError(
                SERVICE,
                message,
                retryable=False,
                user_message=(
                    "I don't have permission to run that query in BigQuery. "
                    "Check the Google Cloud project and credentials."
                ),
            )
        if isinstance(error, google_errors.NotFound):
            return QueryRejectedError(message)
        if isinstance(error, _TRANSIENT):
            return ExternalServiceError(SERVICE, message, retryable=True)
        return ExternalServiceError(SERVICE, f"{type(error).__name__}: {message}", retryable=False)


def describe_parameters(parameters: Iterable[QueryParameter]) -> list[str]:
    """Parameter names and types only, for logs. Values are left out on purpose."""
    return [f"@{p.name}:{p.type}{'[]' if p.is_array else ''}" for p in parameters]
