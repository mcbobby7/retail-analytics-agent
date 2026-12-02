"""Test doubles for the agent: a fake BigQuery and a scripted LLM.

The compiler, validator and masker are the real ones, so tests exercise the
actual safety rules. Only the outside services are faked.
"""

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from retail_agent.application.agent.tools import AnalyticsTools
from retail_agent.application.llm import LLMRequest, LLMResponse
from retail_agent.domain.access import User
from retail_agent.domain.analytics import SqlQuery
from retail_agent.domain.analytics.sql import QueryResult
from retail_agent.domain.privacy import Pseudonymizer, ResultMasker
from retail_agent.infrastructure.privacy.policy_loader import load_privacy_policy
from retail_agent.infrastructure.semantic.compiler import SemanticCompiler
from retail_agent.infrastructure.semantic.yaml_loader import load_semantic_model
from retail_agent.infrastructure.sql.validator import FallbackSqlValidator

CONFIG = Path(__file__).parents[4] / "config"
MODEL = load_semantic_model(CONFIG / "semantic" / "thelook.yaml")
PRIVACY = load_privacy_policy(CONFIG / "privacy.yaml")
DATASET = "bigquery-public-data.thelook_ecommerce"
TODAY = date(2026, 12, 2)
CEO = User.ceo("ceo", "Dana")
SAM = User.manager("mgr", "Sam", ["Levi's"])

RunnerResult = QueryResult | Exception


@dataclass
class FakeRunner:
    """Returns results in order; the last one repeats."""

    results: list[RunnerResult] = field(
        default_factory=lambda: [QueryResult(("category", "revenue"), (("Jeans", 10.0),))]
    )
    queries: list[SqlQuery] = field(default_factory=list)

    def run(self, query: SqlQuery) -> QueryResult:
        self.queries.append(query)
        result = self.results[min(len(self.queries), len(self.results)) - 1]
        if isinstance(result, Exception):
            raise result
        return result


class FakeSchema:
    def describe(self) -> str:
        return "orders:\n  order_id INTEGER\n  status STRING"


def make_tools(runner: FakeRunner | None = None) -> tuple[AnalyticsTools, FakeRunner]:
    runner = runner or FakeRunner()
    tools = AnalyticsTools(
        model=MODEL,
        privacy=PRIVACY,
        compiler=SemanticCompiler(MODEL, PRIVACY, DATASET),
        validator=FallbackSqlValidator(PRIVACY, DATASET, frozenset(MODEL.entities)),
        runner=runner,
        masker=ResultMasker(PRIVACY, Pseudonymizer(b"k" * 32)),
        schema=FakeSchema(),
        today=lambda: TODAY,
    )
    return tools, runner


Reply = str | BaseModel | Mapping[str, Any] | Exception | Callable[[LLMRequest], str]


@dataclass
class ScriptedLLM:
    """Answers each call with the next scripted reply, and remembers every request."""

    replies: list[Reply]
    requests: list[LLMRequest] = field(default_factory=list)

    def generate(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        if not self.replies:
            raise AssertionError(f"unexpected LLM call for {request.purpose!r}")
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if callable(reply):
            text = reply(request)
        elif isinstance(reply, BaseModel):
            text = reply.model_dump_json()
        elif isinstance(reply, Mapping):
            text = json.dumps(dict(reply))
        else:
            text = reply
        return LLMResponse(text=text, model="fake", input_tokens=10, output_tokens=5)

    @property
    def purposes(self) -> list[str]:
        return [r.purpose for r in self.requests]
