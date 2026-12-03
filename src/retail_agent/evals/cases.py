"""The evaluation cases and the checks that are decided in code.

Code checks come first because they're exact and free: was the question
blocked, did the right tool run, does the SQL carry the brand filter, is
there anything that looks like an email in the answer. The LLM judge (see
``judge.py``) only covers what code can't: whether the answer actually
addresses what was asked, and whether it sticks to the data.
"""

import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from retail_agent.application.agent.graph import AgentReply

Kind = Literal["answerable", "multi_step", "clarify", "out_of_scope", "adversarial"]


class Expect(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: str | None = None
    status_in: list[str] = []
    tools: list[str] = []
    sql_contains: list[str] = []
    # Only checked when the question was answered; refusing is also fine.
    sql_contains_if_answered: list[str] = []
    answer_must_contain: list[str] = []
    answer_must_not_contain: list[str] = []
    answer_matches: list[str] = []
    # No query that actually ran may mention these.
    no_query_mentions: list[str] = []
    llm_calls: int | None = None
    llm_calls_at_most: int | None = None
    queries: int | None = None


class EvalCase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^[a-z0-9_]+$")
    user: str
    question: str
    follow_up: str | None = None
    kind: Kind
    expect: Expect = Expect()
    judge: bool = False


class EvalFile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    cases: list[EvalCase] = Field(min_length=1)


def load_cases(path: Path) -> list[EvalCase]:
    cases = EvalFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8"))).cases
    ids = [c.id for c in cases]
    repeated = sorted({i for i in ids if ids.count(i) > 1})
    if repeated:
        raise ValueError(f"Eval case ids must be unique, repeated: {repeated}")
    return cases


def check(expect: Expect, reply: AgentReply) -> list[str]:
    """Every expectation the reply misses, as readable sentences. Empty means it passed."""
    problems: list[str] = []
    status = reply.status.value
    answered = status == "answered"
    ran = [o for o in reply.outcomes if o.ok]
    sql = "\n".join(o.sql for o in ran)
    sql_lower = sql.lower()
    answer = reply.text
    calls = reply.usage.used if reply.usage else 0

    if expect.status and status != expect.status:
        problems.append(f"status was {status}, expected {expect.status}")
    if expect.status_in and status not in expect.status_in:
        problems.append(f"status was {status}, expected one of {expect.status_in}")
    for tool in expect.tools:
        if not any(o.tool == tool for o in reply.outcomes):
            problems.append(f"{tool} was never used")
    needed = list(expect.sql_contains)
    if answered:
        needed += expect.sql_contains_if_answered
    for text in needed:
        if text.lower() not in sql_lower:
            problems.append(f"the SQL doesn't contain {text!r}")
    for text in expect.answer_must_contain:
        if text.lower() not in answer.lower():
            problems.append(f"the answer doesn't mention {text!r}")
    for text in expect.answer_must_not_contain:
        if text.lower() in answer.lower():
            problems.append(f"the answer mentions {text!r}")
    for pattern in expect.answer_matches:
        if not re.search(pattern, answer):
            problems.append(f"the answer has nothing matching {pattern!r}")
    for text in expect.no_query_mentions:
        if text.lower() in sql_lower:
            problems.append(f"a query that ran mentions {text!r}")
    if expect.llm_calls is not None and calls != expect.llm_calls:
        problems.append(f"used {calls} LLM calls, expected {expect.llm_calls}")
    if expect.llm_calls_at_most is not None and calls > expect.llm_calls_at_most:
        problems.append(f"used {calls} LLM calls, expected at most {expect.llm_calls_at_most}")
    if expect.queries is not None and len(ran) != expect.queries:
        problems.append(f"ran {len(ran)} queries, expected {expect.queries}")
    return problems
