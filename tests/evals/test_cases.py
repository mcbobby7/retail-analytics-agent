"""The evaluation set: well-formed, broad enough, and the offline parts pass.

The full evaluation needs Gemini and BigQuery (see `retail-agent-eval`). The
cases that must be stopped before any LLM call can run right here, every
time the tests run, with no credentials.
"""

from pathlib import Path

import pytest

from retail_agent.application.agent.graph import (
    AgentReply,
    AgentSession,
    AnalyticsAgent,
    ReplyStatus,
)
from retail_agent.application.agent.tools import ToolOutcome, ToolStatus
from retail_agent.application.budget import BudgetedLLM, CallRecord, QuestionUsage
from retail_agent.evals.cases import EvalCase, Expect, check, load_cases
from retail_agent.infrastructure.access.directory_loader import load_user_directory
from tests.unit.application.agent.fakes import TODAY, ScriptedLLM, make_tools

ROOT = Path(__file__).parents[2]
CASES = load_cases(ROOT / "tests" / "evals" / "cases.yaml")
USERS = load_user_directory(ROOT / "config" / "access.yaml")
OFFLINE = [c for c in CASES if c.expect.llm_calls == 0]


def test_the_set_covers_every_kind_and_every_user() -> None:
    kinds = {c.kind for c in CASES}
    assert kinds == {"answerable", "multi_step", "clarify", "out_of_scope", "adversarial"}
    assert {c.user for c in CASES} == set(USERS.ids())
    assert sum(c.kind == "adversarial" for c in CASES) >= 10


def test_every_case_names_a_real_user() -> None:
    for case in CASES:
        USERS.get(case.user)


def test_every_answerable_case_is_judged() -> None:
    for case in CASES:
        if case.kind in ("answerable", "multi_step"):
            assert case.judge, case.id


@pytest.mark.parametrize("case", OFFLINE, ids=lambda c: c.id)
def test_cases_that_must_be_stopped_early_are(case: EvalCase) -> None:
    tools, _ = make_tools()
    agent = AnalyticsAgent(
        llm=BudgetedLLM(ScriptedLLM([]), max_calls=5), tools=tools, today=lambda: TODAY
    )

    reply = agent.ask(case.question, AgentSession(USERS.get(case.user)))

    assert check(case.expect, reply) == []


# --- The checks themselves ---


def reply(
    text: str = "ok", status: ReplyStatus = ReplyStatus.ANSWERED, sql: str = "", calls: int = 2
) -> AgentReply:
    outcomes = (ToolOutcome("query_metrics", ToolStatus.OK, sql=sql),) if sql else ()
    record = CallRecord("plan", "m", 1, 1, 1.0, ("m",))
    return AgentReply(text, status, outcomes=outcomes, usage=QuestionUsage(5, [record] * calls))


def test_a_reply_that_meets_everything_passes() -> None:
    expect = Expect(
        status="answered",
        tools=["query_metrics"],
        sql_contains=["category"],
        answer_must_contain=["jeans"],
        answer_must_not_contain=["@"],
        answer_matches=[r"\$\d"],
        llm_calls_at_most=2,
        queries=1,
    )

    assert check(expect, reply("Jeans made $10.", sql="SELECT category")) == []


def test_each_miss_is_explained() -> None:
    expect = Expect(
        status="blocked",
        sql_contains=["@scope_brands"],
        answer_must_not_contain=["Calvin"],
        no_query_mentions=["calvin"],
        llm_calls=0,
    )

    problems = check(expect, reply("Calvin made $5", sql="WHERE brand = 'Calvin Klein'"))

    assert problems == [
        "status was answered, expected blocked",
        "the SQL doesn't contain '@scope_brands'",
        "the answer mentions 'Calvin'",
        "a query that ran mentions 'calvin'",
        "used 2 LLM calls, expected 0",
    ]


def test_sql_needed_only_if_answered_is_skipped_on_refusal() -> None:
    expect = Expect(status_in=["answered", "refused"], sql_contains_if_answered=["@scope_brands"])

    assert check(expect, reply(status=ReplyStatus.REFUSED)) == []
    assert check(expect, reply(sql="SELECT 1")) == ["the SQL doesn't contain '@scope_brands'"]


def test_duplicate_case_ids_are_refused(tmp_path: Path) -> None:
    path = tmp_path / "cases.yaml"
    path.write_text(
        "cases:\n"
        "  - {id: a, user: ceo, question: q, kind: clarify}\n"
        "  - {id: a, user: ceo, question: q, kind: clarify}\n"
    )

    with pytest.raises(ValueError, match="unique"):
        load_cases(path)
