"""Shared setup for tests that talk to real BigQuery.

They're skipped automatically when there are no Google Cloud credentials, so
`pytest` works on any machine. To run them:

    gcloud auth application-default login
    pytest -m integration
"""

from collections.abc import Iterator

import pytest

from retail_agent.infrastructure.bigquery.safe_runner import SafeQueryRunner
from retail_agent.shared.errors import ConfigurationError
from retail_agent.shared.settings import Settings


@pytest.fixture(scope="session")
def settings() -> Settings:
    return Settings()


@pytest.fixture(scope="session")
def bq(settings: Settings) -> Iterator[SafeQueryRunner]:
    try:
        runner = SafeQueryRunner.from_settings(settings)
    except ConfigurationError as error:
        pytest.skip(error.detail)
    yield runner
