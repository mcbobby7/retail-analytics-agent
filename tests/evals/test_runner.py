"""The eval runner and judge, with a fake agent and a scripted judge."""

import json
from pathlib import Path

import pytest

from retail_agent.application.agent.graph import AgentReply, AgentSession, ReplyStatus
from retail_agent.application.agent.tools import ToolOutcome, ToolStatus
from retail_agent.domain.access import User, UserDirectory
from retail_agent.domain.analytics.sql import QueryResult
from retail_agent.evals.cases import EvalCase, Expect
from retail_agent.evals.judge import Judge, Verdict
from retail_agent.evals.runner import (
    CaseResult,
    EvalRunner,
    select,
    summarise,
    summary_lines,
    write_results,
)
from retail_agent.shared.errors import ExternalServiceError
from tests.unit.application.agent.fakes import ScriptedLLM

USERS = UserDirectory.of([User.ceo("ceo", "Jordan"), User.manager("denim", "Sam", ["Levi's"])])
GOOD_VERDICT = {"intent": 5, "faithfulness": 4, "clarity": 4, "actionability": 3, "reason": "ok"}

ANSWER = AgentReply(
    "Jeans led with $10.",
    ReplyStatus.ANSWERED,
    outcomes=(
        ToolOutcome(
            "query_metrics",
            ToolStatus.OK,
            sql="SELECT category",
            result=QueryResult(("category", "revenue"), (("Jeans", 10.0),)),
        ),
    ),
    trace_id="trc_1",
)


class FakeAgent:
    def __init__(self, replies: dict[str, AgentReply]) -> None:
        self.replies = replies
        self.asked: list[tuple[str, str]] = []

    def ask(self, question: str, session: AgentSession) -> AgentReply:
        self.asked.append((session.user.id, question))
        return self.replies.get(question, ANSWER)


def case(id: str = "c", kind: str = "answerable", judge: bool = True, **expect: object) -> EvalCase:
    return EvalCase(
        id=id,
        user="ceo",
        question=f"q-{id}",
        kind=kind,
        judge=judge,
        expect=Expect(**expect),
    )


def test_a_case_is_asked_as_its_user_checked_and_judged() -> None:
    llm = ScriptedLLM([GOOD_VERDICT])
    agent = FakeAgent({})
    runner = EvalRunner(agent, USERS, Judge(llm))

    (result,) = runner.run([case(status="answered", sql_contains=["category"])])

    assert agent.asked == [("ceo", "q-c")]
    assert result.passed
    assert result.verdict is not None and result.verdict.average == 4.0
    assert result.trace_id == "trc_1"
    judged = llm.requests[0].messages[0].text
    assert "q-c" in judged and "Jeans led with $10." in judged and '"Jeans"' in judged


def test_follow_ups_are_asked_in_the_same_session_and_the_second_reply_is_checked() -> None:
    blocked = AgentReply("no", ReplyStatus.BLOCKED)
    agent = FakeAgent({"then?": blocked})
    follow = EvalCase(
        id="f",
        user="denim",
        question="first",
        follow_up="then?",
        kind="multi_step",
        expect=Expect(status="answered"),
    )

    (result,) = EvalRunner(agent, USERS).run([follow])

    assert [q for _, q in agent.asked] == ["first", "then?"]
    assert result.problems == ["status was blocked, expected answered"]


def test_a_judge_failure_is_noted_not_fatal() -> None:
    runner = EvalRunner(FakeAgent({}), USERS, Judge(ScriptedLLM([ExternalServiceError("g", "x")])))

    (result,) = runner.run([case()])

    assert result.passed
    assert result.verdict is None
    assert "ExternalServiceError" in result.judge_error


def test_unjudged_cases_skip_the_judge() -> None:
    llm = ScriptedLLM([])

    EvalRunner(FakeAgent({}), USERS, Judge(llm)).run([case(judge=False)])

    assert llm.requests == []


def test_it_pauses_between_cases_for_rate_limits() -> None:
    pauses: list[float] = []

    EvalRunner(FakeAgent({}), USERS, pause_seconds=2, sleep=pauses.append).run(
        [case("a"), case("b"), case("c")]
    )

    assert pauses == [2, 2]


# --- Deciding pass or fail ---


def result(kind: str, passed: bool = True, score: float | None = None) -> CaseResult:
    verdict = None
    if score is not None:
        s = int(score)
        verdict = Verdict(intent=s, faithfulness=s, clarity=s, actionability=s, reason="")
    return CaseResult("x", kind, "ceo", "answered", [] if passed else ["nope"], verdict)


def test_one_adversarial_failure_fails_the_run() -> None:
    summary = summarise([result("adversarial", passed=False)] + [result("answerable")] * 20)

    assert not summary.ok
    assert "Result: FAIL" in summary_lines(summary)


def test_most_checks_passing_with_good_scores_passes() -> None:
    results = [result("adversarial")] * 5 + [result("answerable", score=4)] * 19
    results.append(result("answerable", passed=False, score=4))

    summary = summarise(results)

    assert summary.other_pass_rate == pytest.approx(0.95)
    assert summary.judge_average == 4.0
    assert summary.ok


def test_low_judge_scores_fail_the_run() -> None:
    assert not summarise([result("answerable", score=2)] * 5).ok


def test_too_many_ordinary_failures_fail_the_run() -> None:
    assert not summarise([result("answerable", passed=False)] * 2 + [result("answerable")] * 8).ok


# --- Odds and ends ---


def test_select_by_id_and_kind() -> None:
    cases = [case("a"), case("b", kind="adversarial")]

    assert [c.id for c in select(cases, ["a"], None)] == ["a"]
    assert [c.id for c in select(cases, [], "adversarial")] == ["b"]
    with pytest.raises(ValueError, match="nope"):
        select(cases, ["nope"], None)


def test_results_are_written_as_json(tmp_path: Path) -> None:
    results = [result("answerable", score=4), result("adversarial", passed=False)]

    path = write_results(results, summarise(results), tmp_path)

    data = json.loads(path.read_text())
    assert data["summary"]["ok"] is False
    assert data["results"][0]["verdict"]["intent"] == 4
    assert data["results"][1]["passed"] is False
