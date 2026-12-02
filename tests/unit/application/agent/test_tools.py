"""The agent's data tools, with the real compiler and validator but a fake BigQuery."""

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pytest

from retail_agent.application.agent.schemas import MetricsQueryInput
from retail_agent.application.agent.tools import AnalyticsTools, ToolStatus
from retail_agent.domain.access import User
from retail_agent.domain.analytics import SqlQuery
from retail_agent.domain.analytics.sql import QueryResult
from retail_agent.domain.privacy import Pseudonymizer, PseudonymVault, ResultMasker
from retail_agent.infrastructure.privacy.policy_loader import load_privacy_policy
from retail_agent.infrastructure.semantic.compiler import SemanticCompiler
from retail_agent.infrastructure.semantic.yaml_loader import load_semantic_model
from retail_agent.infrastructure.sql.validator import FallbackSqlValidator
from retail_agent.shared.errors import ExternalServiceError, QueryRejectedError

CONFIG = Path(__file__).parents[4] / "config"
MODEL = load_semantic_model(CONFIG / "semantic" / "thelook.yaml")
PRIVACY = load_privacy_policy(CONFIG / "privacy.yaml")
DATASET = "bigquery-public-data.thelook_ecommerce"
CEO = User.ceo("ceo", "Dana")
SAM = User.manager("mgr", "Sam", ["Levi's"])


@dataclass
class FakeRunner:
    result: QueryResult | Exception = field(
        default_factory=lambda: QueryResult(("category", "revenue"), (("Jeans", 10.0),))
    )
    queries: list[SqlQuery] = field(default_factory=list)

    def run(self, query: SqlQuery) -> QueryResult:
        self.queries.append(query)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class FakeSchema:
    def describe(self) -> str:
        return "orders:\n  order_id INTEGER"


def tools(runner: FakeRunner | None = None) -> tuple[AnalyticsTools, FakeRunner]:
    runner = runner or FakeRunner()
    return (
        AnalyticsTools(
            model=MODEL,
            privacy=PRIVACY,
            compiler=SemanticCompiler(MODEL, PRIVACY, DATASET),
            validator=FallbackSqlValidator(PRIVACY, DATASET, frozenset(MODEL.entities)),
            runner=runner,
            masker=ResultMasker(PRIVACY, Pseudonymizer(b"k" * 32)),
            schema=FakeSchema(),
            today=lambda: date(2026, 12, 2),
        ),
        runner,
    )


# --- describe_schema ---


def test_the_menu_lists_metrics_and_labelled_dimensions() -> None:
    text = tools()[0].describe_schema()

    assert "- revenue:" in text
    assert "- order_items.created_at [time; grains:" in text
    assert "- users.state [demographic; small groups are hidden]" in text
    assert "- order_items.user_id [customer id; values are pseudonyms" in text
    assert "order_id INTEGER" in text
    assert "email" not in text


# --- query_metrics ---


def test_query_metrics_compiles_runs_and_returns_the_result() -> None:
    t, runner = tools()

    outcome = t.query_metrics(
        {"metrics": ["revenue"], "dimensions": ["products.category"]},
        user=SAM,
        vault=PseudonymVault(),
    )

    assert outcome.status is ToolStatus.OK
    assert "@scope_brands" in outcome.sql
    assert runner.queries[0].parameters[-1].value == ("Levi's",)
    assert '"category": "Jeans"' in outcome.for_model()


def test_a_named_time_range_is_resolved() -> None:
    t, runner = tools()

    t.query_metrics(
        {
            "metrics": ["revenue"],
            "time": {
                "dimension": "order_items.created_at",
                "grain": "month",
                "range": "last_month",
            },
        },
        user=CEO,
        vault=PseudonymVault(),
    )

    values = {p.name: p.value for p in runner.queries[0].parameters}
    assert str(values["time_start"]).startswith("2026-11-01")


def test_a_typo_comes_back_as_fixable_with_a_hint() -> None:
    t, runner = tools()

    outcome = t.query_metrics({"metrics": ["revnue"]}, user=CEO, vault=PseudonymVault())

    assert outcome.status is ToolStatus.FIXABLE
    assert "Did you mean" in outcome.error_for_model
    assert runner.queries == []


def test_a_malformed_spec_is_fixable_too() -> None:
    outcome = tools()[0].query_metrics({"metrics": []}, user=CEO, vault=PseudonymVault())

    assert outcome.status is ToolStatus.FIXABLE


def test_another_brand_is_refused_with_a_message_for_the_person() -> None:
    outcome = tools()[0].query_metrics(
        MetricsQueryInput.model_validate(
            {
                "metrics": ["revenue"],
                "filters": [{"dimension": "products.brand", "op": "eq", "values": ["Nike"]}],
            }
        ),
        user=SAM,
        vault=PseudonymVault(),
    )

    assert outcome.status is ToolStatus.REFUSED
    assert outcome.user_message == "Nike isn't one of the brands you have access to."


def test_customer_ids_are_masked_and_follow_ups_use_the_real_id() -> None:
    runner = FakeRunner(QueryResult(("user_id", "revenue"), ((4242, 99.0),)))
    t, _ = tools(runner)
    vault = PseudonymVault()

    first = t.query_metrics(
        {"metrics": ["revenue"], "dimensions": ["order_items.user_id"], "limit": 5},
        user=CEO,
        vault=vault,
    )
    assert first.result is not None
    pseudonym = first.result.rows[0][0]
    assert "4242" not in first.for_model()

    t.query_metrics(
        {
            "metrics": ["items_sold"],
            "filters": [{"dimension": "order_items.user_id", "op": "eq", "values": [pseudonym]}],
        },
        user=CEO,
        vault=vault,
    )

    assert runner.queries[1].parameters[0].value == 4242


def test_unknown_pseudonyms_cant_be_used_to_guess_ids() -> None:
    outcome = tools()[0].query_metrics(
        {
            "metrics": ["revenue"],
            "filters": [{"dimension": "order_items.user_id", "op": "eq", "values": [123]}],
        },
        user=CEO,
        vault=PseudonymVault(),
    )

    assert outcome.status is ToolStatus.FIXABLE
    assert "isn't a customer from earlier" in outcome.error_for_model


# --- run_sql ---


def test_run_sql_validates_scopes_and_runs() -> None:
    t, runner = tools()

    outcome = t.run_sql("SELECT COUNT(*) AS n FROM orders", user=SAM, vault=PseudonymVault())

    assert outcome.ok
    assert "@scope_brands" in runner.queries[0].sql


def test_run_sql_refuses_pii() -> None:
    outcome = tools()[0].run_sql("SELECT email FROM users", user=CEO, vault=PseudonymVault())

    assert outcome.status is ToolStatus.REFUSED


def test_bigquery_rejecting_the_sql_is_fixable() -> None:
    t, _ = tools(FakeRunner(QueryRejectedError("Unrecognized name: foo")))

    outcome = t.run_sql("SELECT order_id FROM orders", user=CEO, vault=PseudonymVault())

    assert outcome.status is ToolStatus.FIXABLE
    assert "foo" in outcome.error_for_model


def test_bigquery_being_down_is_a_failure() -> None:
    t, _ = tools(FakeRunner(ExternalServiceError("bigquery", "503")))

    outcome = t.run_sql("SELECT order_id FROM orders", user=CEO, vault=PseudonymVault())

    assert outcome.status is ToolStatus.FAILED
    assert outcome.user_message


def test_bugs_are_not_swallowed() -> None:
    t, _ = tools(FakeRunner(RuntimeError("bug")))

    with pytest.raises(RuntimeError):
        t.run_sql("SELECT order_id FROM orders", user=CEO, vault=PseudonymVault())


# --- What the model sees ---


def test_long_results_are_cut_down_for_the_model() -> None:
    rows = tuple((f"cat{i}", float(i)) for i in range(80))
    t, _ = tools(FakeRunner(QueryResult(("category", "revenue"), rows, truncated=True)))

    text = t.query_metrics(
        {"metrics": ["revenue"], "dimensions": ["products.category"]},
        user=CEO,
        vault=PseudonymVault(),
    ).for_model()

    assert "80 row(s)" in text
    assert "30 more row(s) not shown" in text
    assert "hit the row limit" in text
