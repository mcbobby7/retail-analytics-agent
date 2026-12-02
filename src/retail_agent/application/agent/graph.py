"""The agent's workflow as a LangGraph state machine.

    guard ──blocked──────────────────────────────► END
      │
    plan ───clarify / out of scope / chat─────────► END
      │
    execute ──refused or nothing worked───────────► END
      │
    answer ───────────────────────────────────────► END

A normal question costs two LLM calls: one to plan, one to write the answer.
The guard costs nothing. If the plan says the question is out of scope or too
vague, we reply straight away and the answer call is skipped. If every query
failed, we explain without asking the model to dress it up.

Each node is a plain method that takes the state and returns the fields it
changed, so the logic is easy to unit test and the graph only handles flow.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from typing import Literal, TypedDict, cast

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from retail_agent.application.agent import prompts
from retail_agent.application.agent.guard import GuardVerdict, InputGuard
from retail_agent.application.agent.schemas import MAX_STEPS, Plan, QueryStep
from retail_agent.application.agent.tools import AnalyticsTools, ToolOutcome, ToolStatus
from retail_agent.application.budget import BudgetedLLM, QuestionUsage
from retail_agent.application.llm import LLMMessage, LLMRequest
from retail_agent.domain.access import User
from retail_agent.domain.privacy import PseudonymVault
from retail_agent.shared.errors import AgentError

logger = logging.getLogger(__name__)


class ReplyStatus(StrEnum):
    ANSWERED = "answered"
    BLOCKED = "blocked"  # stopped by the input guard
    CLARIFY = "clarify"  # the planner needs more detail
    DECLINED = "declined"  # out of scope, or small talk
    REFUSED = "refused"  # a policy said no (brand scope, PII)
    FAILED = "failed"  # something broke


@dataclass(frozen=True, slots=True)
class AgentReply:
    text: str
    status: ReplyStatus
    outcomes: tuple[ToolOutcome, ...] = ()
    usage: QuestionUsage | None = None
    guard: GuardVerdict | None = None
    plan: Plan | None = None

    @property
    def sql(self) -> list[str]:
        return [o.sql for o in self.outcomes if o.sql]


@dataclass
class Turn:
    question: str
    answer: str


@dataclass
class AgentSession:
    """What the agent keeps between questions in one chat."""

    user: User
    vault: PseudonymVault = field(default_factory=PseudonymVault)
    history: list[Turn] = field(default_factory=list)


class AgentState(TypedDict, total=False):
    question: str
    session: AgentSession
    verdict: GuardVerdict
    plan: Plan
    outcomes: list[ToolOutcome]
    answer: str
    status: ReplyStatus


Route = Literal["continue", "stop"]


class AnalyticsAgent:
    def __init__(
        self,
        *,
        llm: BudgetedLLM,
        tools: AnalyticsTools,
        guard: InputGuard | None = None,
        today: Callable[[], date] = date.today,
    ) -> None:
        self._llm = llm
        self._tools = tools
        self._guard = guard or InputGuard()
        self._today = today
        self._graph = self._build()

    # --- Wiring ---

    def _build(self) -> CompiledStateGraph[AgentState, None, AgentState, AgentState]:
        graph = StateGraph(AgentState)
        graph.add_node("guard", self.guard_node)
        graph.add_node("plan", self.plan_node)
        graph.add_node("execute", self.execute_node)
        graph.add_node("answer", self.answer_node)

        graph.add_edge(START, "guard")
        graph.add_conditional_edges("guard", self._route, {"continue": "plan", "stop": END})
        graph.add_conditional_edges("plan", self._route, {"continue": "execute", "stop": END})
        graph.add_conditional_edges("execute", self._route, {"continue": "answer", "stop": END})
        graph.add_edge("answer", END)
        return graph.compile()

    @staticmethod
    def _route(state: AgentState) -> Route:
        # A node that has decided the reply sets "status"; that ends the run.
        return "stop" if "status" in state else "continue"

    # --- Entry point ---

    def ask(self, question: str, session: AgentSession) -> AgentReply:
        usage = self._llm.start_question()
        try:
            # invoke() is typed as returning a plain dict; it's our state shape.
            state = cast(AgentState, self._graph.invoke({"question": question, "session": session}))
        except AgentError as error:
            logger.warning("question failed: %s", error.detail or error)
            return AgentReply(error.user_message, ReplyStatus.FAILED, usage=usage)
        return AgentReply(
            text=state.get("answer", ""),
            status=state.get("status", ReplyStatus.ANSWERED),
            outcomes=tuple(state.get("outcomes", [])),
            usage=usage,
            guard=state.get("verdict"),
            plan=state.get("plan"),
        )

    # --- Nodes ---

    def guard_node(self, state: AgentState) -> AgentState:
        verdict = self._guard.check(state["question"])
        if verdict.allowed:
            return {"verdict": verdict}
        logger.info("guard blocked a question", extra={"category": verdict.category})
        return {"verdict": verdict, "answer": verdict.message, "status": ReplyStatus.BLOCKED}

    def plan_node(self, state: AgentState) -> AgentState:
        session = state["session"]
        system = prompts.planner_prompt(
            menu=self._tools.describe_schema(),
            user=session.user,
            today=self._today(),
            max_steps=MAX_STEPS,
        )
        request = LLMRequest(
            system=system,
            messages=(LLMMessage("user", state["question"]),),
            response_schema=Plan,
            purpose="plan",
        )
        plan = self._llm.generate(request).parse(Plan)

        if plan.intent != "analysis" or not plan.steps:
            status = ReplyStatus.CLARIFY if plan.intent == "clarify" else ReplyStatus.DECLINED
            reply = plan.reply or (
                "Could you tell me a bit more about what you'd like to know?"
                if status is ReplyStatus.CLARIFY
                else "I can help with questions about sales, products, orders and customers."
            )
            return {"plan": plan, "answer": reply, "status": status}
        return {"plan": plan}

    def execute_node(self, state: AgentState) -> AgentState:
        session = state["session"]
        outcomes = [self._run_step(step, session) for step in state["plan"].steps]

        refused = next((o for o in outcomes if o.status is ToolStatus.REFUSED), None)
        if refused:
            return {
                "outcomes": outcomes,
                "answer": refused.user_message,
                "status": ReplyStatus.REFUSED,
            }
        if not any(o.ok for o in outcomes):
            return {
                "outcomes": outcomes,
                "answer": self._failure_message(outcomes),
                "status": ReplyStatus.FAILED,
            }
        return {"outcomes": outcomes}

    def answer_node(self, state: AgentState) -> AgentState:
        results = [o.for_model() for o in state["outcomes"]]
        request = LLMRequest(
            system=prompts.answer_prompt(today=self._today()),
            messages=(LLMMessage("user", prompts.results_message(state["question"], results)),),
            temperature=0.2,
            purpose="answer",
        )
        text = self._llm.generate(request).text.strip()
        return {"answer": text, "status": ReplyStatus.ANSWERED}

    # --- Helpers ---

    def _run_step(self, step: QueryStep, session: AgentSession) -> ToolOutcome:
        if step.tool == "query_metrics":
            if step.metrics_query is None:
                return ToolOutcome(
                    step.tool, ToolStatus.FIXABLE, error_for_model="metrics_query is missing."
                )
            return self._tools.query_metrics(
                step.metrics_query, user=session.user, vault=session.vault
            )
        if not step.sql:
            return ToolOutcome(step.tool, ToolStatus.FIXABLE, error_for_model="sql is missing.")
        return self._tools.run_sql(step.sql, user=session.user, vault=session.vault)

    @staticmethod
    def _failure_message(outcomes: list[ToolOutcome]) -> str:
        for outcome in outcomes:
            if outcome.status is ToolStatus.FAILED and outcome.user_message:
                return outcome.user_message
        return (
            "I couldn't put together a working query for that. "
            "Could you rephrase it, or break it into smaller questions?"
        )
