"""Bounded self-correction: fixing a broken or empty step, and knowing when to stop."""

from typing import Any

from retail_agent.application.agent.graph import AgentSession, AnalyticsAgent, ReplyStatus
from retail_agent.application.budget import BudgetedLLM
from retail_agent.domain.analytics.sql import QueryResult
from retail_agent.shared.errors import QueryRejectedError
from tests.unit.application.agent.fakes import (
    CEO,
    SAM,
    TODAY,
    FakeRunner,
    Reply,
    ScriptedLLM,
    make_tools,
)

EMPTY = QueryResult(("revenue",), ())
ONE_ROW = QueryResult(("revenue",), ((1234.0,),))


def metrics_step(metrics: list[str], **extra: Any) -> dict[str, Any]:
    return {
        "tool": "query_metrics",
        "purpose": "revenue",
        "metrics_query": {"metrics": metrics, **extra},
    }


def plan(*steps: dict[str, Any]) -> dict[str, Any]:
    return {"intent": "analysis", "steps": list(steps)}


def fixed(step: dict[str, Any]) -> dict[str, Any]:
    return {"give_up": False, "reason": "typo", "step": step}


GIVE_UP = {"give_up": True, "reason": "can't be done"}


def agent(
    replies: list[Reply], runner: FakeRunner | None = None, max_calls: int = 5
) -> tuple[AnalyticsAgent, ScriptedLLM, FakeRunner]:
    llm = ScriptedLLM(replies)
    tools, runner = make_tools(runner or FakeRunner([ONE_ROW]))
    budgeted = BudgetedLLM(llm, max_calls=max_calls)
    return AnalyticsAgent(llm=budgeted, tools=tools, today=lambda: TODAY), llm, runner


def test_a_typo_in_a_metric_is_fixed_with_one_repair_call() -> None:
    a, llm, runner = agent(
        [plan(metrics_step(["revnue"])), fixed(metrics_step(["revenue"])), "Revenue was $1,234."]
    )

    reply = a.ask("Total revenue?", AgentSession(CEO))

    assert reply.status is ReplyStatus.ANSWERED
    assert llm.purposes == ["plan", "repair", "answer"]
    assert len(runner.queries) == 1  # the typo never reached BigQuery
    repair_input = llm.requests[1].messages[0].text
    assert "Did you mean: revenue" in repair_input
    assert '"revnue"' in repair_input


def test_sql_errors_from_bigquery_are_fed_back_for_repair() -> None:
    sql_step = {"tool": "run_sql", "purpose": "n", "sql": "SELECT COUNT(oops) AS n FROM orders"}
    good_sql = {"tool": "run_sql", "purpose": "n", "sql": "SELECT COUNT(*) AS n FROM orders"}
    runner = FakeRunner([QueryRejectedError("Unrecognized name: oops"), ONE_ROW])
    a, llm, _ = agent([plan(sql_step), fixed(good_sql), "There are 1,234."], runner)

    reply = a.ask("How many orders?", AgentSession(CEO))

    assert reply.status is ReplyStatus.ANSWERED
    assert "Unrecognized name: oops" in llm.requests[1].messages[0].text
    assert reply.sql[0].endswith("FROM `bigquery-public-data`.thelook_ecommerce.orders AS orders")


def test_an_empty_result_gets_a_second_look() -> None:
    runner = FakeRunner([EMPTY, ONE_ROW])
    wrong = metrics_step(
        ["revenue"], filters=[{"dimension": "products.brand", "op": "eq", "values": ["levis"]}]
    )
    right = metrics_step(
        ["revenue"], filters=[{"dimension": "products.brand", "op": "eq", "values": ["Levi's"]}]
    )
    a, llm, runner = agent([plan(wrong), fixed(right), "Levi's made $1,234."], runner)

    reply = a.ask("Levi's revenue?", AgentSession(CEO))

    assert "returned no rows" in llm.requests[1].messages[0].text
    assert len(runner.queries) == 2
    assert reply.outcomes[0].result == ONE_ROW


def test_an_empty_result_can_be_confirmed_as_correct() -> None:
    a, llm, _ = agent(
        [plan(metrics_step(["revenue"])), GIVE_UP, "There were no sales."], FakeRunner([EMPTY])
    )

    reply = a.ask("Revenue yesterday?", AgentSession(CEO))

    assert reply.status is ReplyStatus.ANSWERED
    assert llm.purposes == ["plan", "repair", "answer"]


def test_repairs_stop_after_two_attempts() -> None:
    bad = metrics_step(["revnue"])
    a, llm, _ = agent([plan(bad), fixed(bad), fixed(bad)])

    reply = a.ask("Revenue?", AgentSession(CEO))

    assert reply.status is ReplyStatus.FAILED
    assert llm.purposes == ["plan", "repair", "repair"]
    assert "rephrase" in reply.text


def test_giving_up_on_an_error_stops_straight_away() -> None:
    a, llm, _ = agent([plan(metrics_step(["revnue"])), GIVE_UP])

    reply = a.ask("Revenue?", AgentSession(CEO))

    assert reply.status is ReplyStatus.FAILED
    assert llm.purposes == ["plan", "repair"]


def test_a_repair_never_uses_the_last_call_needed_for_the_answer() -> None:
    # Budget of 2: plan + answer. There's no room for a repair, so we answer with what we have.
    a, llm, _ = agent(
        [plan(metrics_step(["revenue"]), metrics_step(["revnue"])), "Partial answer."],
        max_calls=2,
    )

    reply = a.ask("Revenue and more?", AgentSession(CEO))

    assert reply.status is ReplyStatus.ANSWERED
    assert llm.purposes == ["plan", "answer"]
    assert "fixable" in llm.requests[1].messages[0].text


def test_refusals_are_never_repaired() -> None:
    nike = metrics_step(
        ["revenue"], filters=[{"dimension": "products.brand", "op": "eq", "values": ["Nike"]}]
    )
    llm = ScriptedLLM([plan(nike)])
    tools, _ = make_tools()
    a = AnalyticsAgent(llm=BudgetedLLM(llm, max_calls=5), tools=tools, today=lambda: TODAY)
    reply = a.ask("Nike revenue?", AgentSession(SAM))

    assert reply.status is ReplyStatus.REFUSED
    assert llm.purposes == ["plan"]
