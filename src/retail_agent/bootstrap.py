"""The composition root: the one place that knows about every concrete class.

Everything else depends on interfaces (ports). Here we read the config, pick
the real adapters (BigQuery, Gemini, SQLite...) and plug them in. Swapping an
adapter, say a different LLM, means changing this file and nothing else.
"""

from dataclasses import dataclass
from pathlib import Path

from retail_agent.application.agent.graph import AnalyticsAgent
from retail_agent.application.agent.tools import AnalyticsTools
from retail_agent.application.budget import BudgetedLLM
from retail_agent.application.knowledge.drafts import DraftTrios
from retail_agent.application.personalization.service import Preferences
from retail_agent.application.ports import ReportRepository, TrioRetriever
from retail_agent.application.reports.delete_reports import DeleteReports
from retail_agent.application.reports.save_report import SaveReport
from retail_agent.domain.analytics import SemanticModel
from retail_agent.domain.privacy import PrivacyPolicy, Pseudonymizer, ResultMasker
from retail_agent.infrastructure.bigquery.safe_runner import SafeQueryRunner, connect_bigquery
from retail_agent.infrastructure.bigquery.schema_catalog import SchemaCatalog
from retail_agent.infrastructure.knowledge.trio_files import FolderDraftStore, load_trios
from retail_agent.infrastructure.llm.gemini import GeminiClient
from retail_agent.infrastructure.llm.resilience import NamedModel, ResilientLLM
from retail_agent.infrastructure.persistence.preference_store import SqlitePreferenceStore
from retail_agent.infrastructure.persistence.report_repository import SqliteReportRepository
from retail_agent.infrastructure.persistence.sqlite import open_database
from retail_agent.infrastructure.persistence.trace_store import SqliteTraceStore
from retail_agent.infrastructure.personalization.persona_file import PersonaFile
from retail_agent.infrastructure.privacy.policy_loader import load_privacy_policy
from retail_agent.infrastructure.retrieval.embeddings import (
    EmbeddingRetriever,
    FallbackRetriever,
    gemini_embedder,
)
from retail_agent.infrastructure.retrieval.tfidf import TfidfRetriever
from retail_agent.infrastructure.semantic.compiler import SemanticCompiler
from retail_agent.infrastructure.semantic.yaml_loader import load_semantic_model
from retail_agent.infrastructure.sql.validator import FallbackSqlValidator
from retail_agent.shared.settings import Settings

SEMANTIC_FILE = Path("semantic") / "thelook.yaml"
PRIVACY_FILE = Path("privacy.yaml")
PERSONA_FILE = Path("persona.yaml")


@dataclass(frozen=True, slots=True)
class Config:
    """Everything read from the config folder. Loaded first, so mistakes show up early."""

    model: SemanticModel
    privacy: PrivacyPolicy


@dataclass(frozen=True, slots=True)
class App:
    settings: Settings
    config: Config
    agent: AnalyticsAgent
    llm: BudgetedLLM
    reports: ReportRepository
    traces: SqliteTraceStore
    preferences: Preferences
    drafts: DraftTrios
    persona: PersonaFile
    save_report: SaveReport
    delete_reports: DeleteReports


def load_config(settings: Settings) -> Config:
    return Config(
        model=load_semantic_model(settings.config_dir / SEMANTIC_FILE),
        privacy=load_privacy_policy(settings.config_dir / PRIVACY_FILE),
    )


def build_llm(settings: Settings) -> BudgetedLLM:
    models = [NamedModel(settings.gemini_model, GeminiClient.from_settings(settings))]
    if settings.gemini_fallback_model and settings.gemini_fallback_model != settings.gemini_model:
        fallback = GeminiClient.from_settings(settings, model=settings.gemini_fallback_model)
        models.append(NamedModel(settings.gemini_fallback_model, fallback))
    return BudgetedLLM(ResilientLLM(models), max_calls=settings.llm_max_calls_per_question)


def build_tools(settings: Settings, config: Config) -> AnalyticsTools:
    bigquery = connect_bigquery(settings)
    secret = settings.pseudonym_secret
    pseudonymizer = Pseudonymizer(secret.get_secret_value().encode() if secret else None)
    return AnalyticsTools(
        model=config.model,
        privacy=config.privacy,
        compiler=SemanticCompiler(config.model, config.privacy, settings.bq_dataset),
        validator=FallbackSqlValidator(
            config.privacy, settings.bq_dataset, frozenset(config.model.entities)
        ),
        runner=SafeQueryRunner.wrap(bigquery, settings),
        masker=ResultMasker(config.privacy, pseudonymizer),
        schema=SchemaCatalog(
            bigquery.get_table_schema,
            config.model.entities,
            config.privacy,
            settings.database_path.parent / "schema_cache.json",
        ),
    )


def build_retriever(settings: Settings) -> TrioRetriever:
    trios = load_trios(settings.golden_dir / "trios")
    tfidf = TfidfRetriever(trios)
    if settings.trio_retrieval == "embeddings" and settings.gemini_api_key is not None:
        embed = gemini_embedder(settings.gemini_api_key.get_secret_value())
        return FallbackRetriever(EmbeddingRetriever(trios, embed), tfidf)
    return tfidf


def build_app(settings: Settings) -> App:
    """Wire everything up. Raises ConfigurationError with a readable message if setup is missing."""
    config = load_config(settings)
    llm = build_llm(settings)
    tools = build_tools(settings, config)
    database = open_database(settings.database_path)
    reports = SqliteReportRepository(database)
    traces = SqliteTraceStore(database)
    preferences = Preferences(SqlitePreferenceStore(database))
    persona = PersonaFile(settings.config_dir / PERSONA_FILE)
    return App(
        settings=settings,
        config=config,
        agent=AnalyticsAgent(
            llm=llm,
            tools=tools,
            traces=traces,
            retriever=build_retriever(settings),
            examples_k=settings.trio_top_k,
            preferences=preferences,
            persona=persona,
        ),
        llm=llm,
        reports=reports,
        traces=traces,
        preferences=preferences,
        drafts=DraftTrios(FolderDraftStore(settings.golden_dir / "drafts")),
        persona=persona,
        save_report=SaveReport(llm=llm, repository=reports, persona=persona),
        delete_reports=DeleteReports(reports),
    )
