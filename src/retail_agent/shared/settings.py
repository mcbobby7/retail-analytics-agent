"""Runtime settings, read from environment variables or a local .env file.

Credentials always come from the environment of whoever runs the agent, so the
same code works with any GCP project and Gemini key. Nothing here is tied to a
specific account.
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]

ONE_GIB = 1024**3


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        frozen=True,
    )

    # --- Gemini ---
    # The google-genai SDK accepts either name, so we do too.
    gemini_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    )
    gemini_model: str = "gemini-3.8-flash"
    # Used when the main model is rate limited or down. Flash-Lite has higher free-tier limits.
    gemini_fallback_model: str = "gemini-3.5-flash-lite"
    # How long one call may take before we try something else. Gemini's minimum is 10.
    gemini_timeout_seconds: float = Field(default=20.0, ge=10)
    # For the evaluation's LLM judge. Ideally a stronger model than the one being judged.
    eval_judge_model: str | None = None
    # The client asked for roughly 2-5 LLM calls per question.
    llm_max_calls_per_question: int = Field(default=5, ge=1, le=10)

    # --- BigQuery ---
    # None means "use the project from Application Default Credentials".
    google_cloud_project: str | None = None
    # Path to a service account key file. None means the gcloud login.
    google_application_credentials: Path | None = None
    bq_dataset: str = "bigquery-public-data.thelook_ecommerce"
    bq_max_bytes_billed: int = Field(default=ONE_GIB, gt=0)
    bq_timeout_seconds: float = Field(default=60.0, gt=0)
    bq_max_rows: int = Field(default=1000, gt=0)

    # --- Privacy ---
    # Key for turning customer ids into pseudonyms. Set it to keep pseudonyms the
    # same between runs; leave it empty and a random one is used each run.
    pseudonym_secret: SecretStr | None = None

    # --- Golden Bucket ---
    golden_dir: Path = Path("golden")
    # tfidf needs nothing extra. embeddings uses the Gemini embedding API, with
    # TF-IDF as the fallback when it's unavailable.
    trio_retrieval: Literal["tfidf", "embeddings"] = "tfidf"
    trio_top_k: int = Field(default=3, ge=0, le=10)

    # --- Local storage and config ---
    database_path: Path = Path("data/agent.db")
    config_dir: Path = Path("config")
    log_level: LogLevel = "INFO"

    @field_validator("google_cloud_project", "google_application_credentials", mode="before")
    @classmethod
    def _blank_means_not_set(cls, value: object) -> object:
        # .env.example has GOOGLE_CLOUD_PROJECT= with nothing after it.
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("log_level", mode="before")
    @classmethod
    def _uppercase_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load settings once and reuse them for the rest of the process."""
    return Settings()
