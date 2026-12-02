from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import ValidationError

from retail_agent.shared.settings import ONE_GIB, Settings, get_settings

ENV_VARS = [
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GEMINI_MODEL",
    "GEMINI_FALLBACK_MODEL",
    "LLM_MAX_CALLS_PER_QUESTION",
    "GOOGLE_CLOUD_PROJECT",
    "BQ_DATASET",
    "BQ_MAX_BYTES_BILLED",
    "BQ_TIMEOUT_SECONDS",
    "BQ_MAX_ROWS",
    "DATABASE_PATH",
    "CONFIG_DIR",
    "LOG_LEVEL",
]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Run each test in an empty folder with none of our variables set,
    so a developer's own .env or shell can't change the outcome."""
    for name in ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_defaults_work_without_any_configuration() -> None:
    settings = Settings()

    assert settings.gemini_api_key is None
    assert settings.gemini_model == "gemini-3.8-flash"
    assert settings.gemini_fallback_model == "gemini-3.5-flash-lite"
    assert settings.llm_max_calls_per_question == 5
    assert settings.google_cloud_project is None
    assert settings.bq_dataset == "bigquery-public-data.thelook_ecommerce"
    assert settings.bq_max_bytes_billed == ONE_GIB
    assert settings.bq_max_rows == 1000
    assert settings.database_path == Path("data/agent.db")
    assert settings.log_level == "INFO"


def test_environment_variables_override_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "their-project")
    monkeypatch.setenv("GEMINI_MODEL", "some-other-model")
    monkeypatch.setenv("BQ_MAX_ROWS", "250")

    settings = Settings()

    assert settings.gemini_api_key is not None
    assert settings.gemini_api_key.get_secret_value() == "test-key"
    assert settings.google_cloud_project == "their-project"
    assert settings.gemini_model == "some-other-model"
    assert settings.bq_max_rows == 250


def test_google_api_key_is_accepted_as_an_alternative(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_API_KEY", "from-google-var")

    settings = Settings()

    assert settings.gemini_api_key is not None
    assert settings.gemini_api_key.get_secret_value() == "from-google-var"


def test_values_are_read_from_a_dotenv_file(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("GEMINI_API_KEY=from-dotenv\nLOG_LEVEL=debug\n")

    settings = Settings()

    assert settings.gemini_api_key is not None
    assert settings.gemini_api_key.get_secret_value() == "from-dotenv"
    assert settings.log_level == "DEBUG"


def test_api_key_never_shows_up_when_settings_are_printed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "super-secret-value")

    settings = Settings()

    assert "super-secret-value" not in repr(settings)
    assert "super-secret-value" not in str(settings.model_dump())


@pytest.mark.parametrize("calls", ["0", "11"])
def test_llm_call_budget_must_stay_in_a_sane_range(
    monkeypatch: pytest.MonkeyPatch, calls: str
) -> None:
    monkeypatch.setenv("LLM_MAX_CALLS_PER_QUESTION", calls)

    with pytest.raises(ValidationError):
        Settings()


def test_unknown_log_level_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "LOUD")

    with pytest.raises(ValidationError):
        Settings()


def test_settings_cannot_be_changed_after_loading() -> None:
    settings = Settings()

    with pytest.raises(ValidationError):
        settings.bq_max_rows = 5  # type: ignore[misc]  # writing to it is the point of the test


def test_get_settings_loads_once_and_reuses_the_result() -> None:
    assert get_settings() is get_settings()
