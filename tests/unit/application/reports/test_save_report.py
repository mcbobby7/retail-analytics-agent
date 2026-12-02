"""Saving the last answer as a report."""

from datetime import UTC, datetime

import pytest

from retail_agent.application.agent.graph import AgentReply, ReplyStatus
from retail_agent.application.agent.schemas import Plan
from retail_agent.application.agent.tools import ToolOutcome, ToolStatus
from retail_agent.application.budget import BudgetedLLM
from retail_agent.application.reports.save_report import SaveReport, entities_from_reply
from retail_agent.domain.access import User
from retail_agent.domain.analytics.sql import QueryResult
from retail_agent.domain.reports import ConversationId, Report
from retail_agent.infrastructure.persistence.report_repository import SqliteReportRepository
from retail_agent.infrastructure.persistence.sqlite import open_database
from retail_agent.shared.errors import ExternalServiceError, NotFoundError
from tests.unit.application.agent.fakes import Reply, ScriptedLLM

NOW = datetime(2026, 12, 2, 9, 30, tzinfo=UTC)
SAM = User.manager("denim", "Sam Rivera", ["Levi's", "Wrangler"])
CONVERSATION = ConversationId("conv_abc")

REPLY = AgentReply(
    text="Levi's led with $1,200, then Wrangler with $800.",
    status=ReplyStatus.ANSWERED,
    outcomes=(
        ToolOutcome(
            "query_metrics",
            ToolStatus.OK,
            result=QueryResult(("brand", "revenue"), (("Levi's", 1200.0), ("Wrangler", 800.0))),
        ),
    ),
    plan=Plan.model_validate(
        {
            "intent": "analysis",
            "steps": [
                {
                    "tool": "query_metrics",
                    "purpose": "x",
                    "metrics_query": {
                        "metrics": ["revenue"],
                        "filters": [
                            {"dimension": "products.category", "op": "eq", "values": ["Jeans"]}
                        ],
                    },
                }
            ],
        }
    ),
)
DRAFT = {
    "title": "Denim revenue by brand",
    "summary": "Levi's is ahead of Wrangler.",
    "insights": ["Levi's made $1,200", "Wrangler made $800"],
    "action_items": ["Restock Levi's 501s"],
    "entities": ["Levi's", "Wrangler", "Denim"],
}


def saver(replies: list[Reply]) -> tuple[SaveReport, SqliteReportRepository, ScriptedLLM]:
    llm = ScriptedLLM(replies)
    repo = SqliteReportRepository(open_database(":memory:"))
    use_case = SaveReport(llm=BudgetedLLM(llm, max_calls=5), repository=repo, now=lambda: NOW)
    return use_case, repo, llm


def save(
    use_case: SaveReport, reply: AgentReply | None = REPLY, title: str | None = None
) -> Report:
    return use_case.save(
        user=SAM,
        conversation_id=CONVERSATION,
        question="Revenue by brand for jeans?",
        reply=reply,
        title=title,
    )


def test_a_report_has_a_summary_insights_and_action_items() -> None:
    use_case, repo, llm = saver([DRAFT])

    report = save(use_case)

    assert repo.get(report.id) == report
    assert report.title == "Denim revenue by brand"
    assert report.owner_id == "denim"
    assert report.conversation_id == "conv_abc"
    assert "## Summary\n\nLevi's is ahead of Wrangler." in report.body
    assert "## Key insights\n\n- Levi's made $1,200" in report.body
    assert "## Action items\n\n- Restock Levi's 501s" in report.body
    assert 'from the question: "Revenue by brand for jeans?"' in report.body
    assert llm.purposes == ["report"]


def test_entities_come_from_the_data_the_filters_and_the_model() -> None:
    use_case, _, _ = saver([DRAFT])

    report = save(use_case)

    assert {"Levi's", "Wrangler", "Jeans", "Denim"} <= report.mentioned_entities
    assert report.mentions("Jeans")


def test_entities_from_the_data_alone() -> None:
    assert entities_from_reply(REPLY) == {"Levi's", "Wrangler", "Jeans"}


def test_a_title_given_by_the_person_wins() -> None:
    use_case, _, _ = saver([DRAFT])

    assert save(use_case, title="Q4 denim check").title == "Q4 denim check"


def test_if_the_llm_fails_the_answer_is_still_saved() -> None:
    use_case, repo, _ = saver([ExternalServiceError("gemini", "503")])

    report = save(use_case)

    assert repo.get(report.id) is not None
    assert report.title == "Revenue by brand for jeans?"
    assert "Levi's led with $1,200" in report.body
    assert {"Levi's", "Wrangler"} <= report.mentioned_entities


@pytest.mark.parametrize(
    "reply", [None, AgentReply("Which period?", ReplyStatus.CLARIFY)], ids=["none", "clarify"]
)
def test_there_must_be_an_answer_to_save(reply: AgentReply | None) -> None:
    use_case, _, llm = saver([])

    with pytest.raises(NotFoundError) as caught:
        save(use_case, reply=reply)

    assert "Ask a question first" in caught.value.user_message
    assert llm.requests == []


def test_personal_details_never_make_it_into_a_report() -> None:
    leaky = {**DRAFT, "summary": "Email jane@example.com about it."}
    use_case, _, _ = saver([leaky])

    assert "jane@example.com" not in save(use_case).body
