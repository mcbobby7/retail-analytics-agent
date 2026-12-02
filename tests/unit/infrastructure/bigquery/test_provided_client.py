"""The BigQuery client came with the assignment. These checks keep it exactly as supplied."""

import hashlib
from pathlib import Path

from retail_agent.infrastructure.bigquery.bq_client import BigQueryRunner

PROVIDED = Path(__file__).parents[4] / "src/retail_agent/infrastructure/bigquery/bq_client.py"
SUPPLIED_SHA256 = "ced15e7879b0770893e5e2efb74c8ff30f5d9f4474fec07a53dd20c72b875f14"


def test_provided_client_is_unchanged() -> None:
    assert hashlib.sha256(PROVIDED.read_bytes()).hexdigest() == SUPPLIED_SHA256


def test_provided_client_defaults_to_the_thelook_dataset() -> None:
    assert BigQueryRunner.__init__.__defaults__ == (
        None,
        "bigquery-public-data.thelook_ecommerce",
    )
