"""The composition root wires real classes together without touching the network."""

from pathlib import Path

import pytest
from pydantic import SecretStr

from retail_agent import bootstrap
from retail_agent.application.agent.graph import AnalyticsAgent
from retail_agent.infrastructure.bigquery.bq_client import BigQueryRunner
from retail_agent.shared.errors import ConfigurationError
from retail_agent.shared.settings import Settings

ROOT = Path(__file__).parents[2]


def settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "gemini_api_key": SecretStr("test-key"),
        "config_dir": ROOT / "config",
        "google_cloud_project": "test-project",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


class FakeBigQuery:
    client = object()

    def get_table_schema(self, table: str) -> list[dict[str, object]]:
        return []


def test_the_config_files_load() -> None:
    config = bootstrap.load_config(settings())

    assert "revenue" in config.model.metrics
    assert config.privacy.min_group_size == 5


def test_the_llm_stack_has_a_fallback_and_a_budget() -> None:
    llm = bootstrap.build_llm(settings(llm_max_calls_per_question=4))

    assert llm.start_question().max_calls == 4


def test_a_missing_gemini_key_is_a_setup_error() -> None:
    with pytest.raises(ConfigurationError):
        bootstrap.build_llm(settings(gemini_api_key=None))


def test_the_whole_app_wires_up(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(bootstrap, "connect_bigquery", lambda s: FakeBigQuery())

    app = bootstrap.build_app(settings(database_path=tmp_path / "agent.db"))

    assert isinstance(app.agent, AnalyticsAgent)


def test_missing_google_credentials_are_a_setup_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_credentials(*args: object, **kwargs: object) -> BigQueryRunner:
        raise OSError("Project was not passed and could not be determined")

    monkeypatch.setattr(
        "retail_agent.infrastructure.bigquery.safe_runner.BigQueryRunner", no_credentials
    )

    with pytest.raises(ConfigurationError) as caught:
        bootstrap.build_app(settings())

    assert "gcloud auth application-default login" in caught.value.user_message
