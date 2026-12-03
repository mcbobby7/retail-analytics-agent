"""The agent's workflow as a LangGraph state machine.

    guard ──blocked──────────────────────────────► END
      │
    plan ───clarify / out of scope / chat─────────► END
      │
    execute
      │
    review ──refused, or nothing worked───────────► END
      │  ▲
      │  └── repair (a fixable error or an empty result, at most twice)
      │
    answer ───────────────────────────────────────► END

A normal question costs two LLM calls: one to plan, one to write the answer.
The guard costs nothing. If the plan says the question is out of scope or too
vague, we reply straight away and the answer call is skipped. If every query
failed, we explain without asking the model to dress it up.

Self-correction is bounded on purpose. A step that failed with an error the
model can fix (an unknown metric, bad SQL) or that came back empty gets one
repair call, which sees the error and returns a corrected step. There are at
most ``MAX_REPAIRS`` per question, and a repair only happens if there's still
a call left for the answer afterwards, so the call budget is never blown by
retries. The repair can also say "the empty result is genuinely correct",
in which case we keep it and move on.

If Gemini fails once there are results, we show them as plain tables rather
than throwing them away.

Each node is a plain method that takes the state and returns the fields it
changed, so the logic is easy to unit test and the graph only handles flow.
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from enum import StrEnum
from typing import Literal, Protocol, TypedDict, cast

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from retail_agent.application.agent import prompts
from retail_agent.application.agent.guard import GuardVerdict, InputGuard
from retail_agent.application.agent.memory import ConversationMemory, Turn
from retail_agent.application.agent.plain_answer import plain_answer
from retail_agent.application.agent.schemas import MAX_STEPS, Plan, QueryStep, Repair
from retail_agent.application.agent.scrubber import OutputScrubber
from retail_agent.application.agent.tools import AnalyticsTools, ToolOutcome, ToolStatus
from retail_agent.application.budget import BudgetedLLM, QuestionUsage
from retail_agent.application.llm import LLMMessage, LLMRequest
from retail_agent.application.personalization.service import Preferences
from retail_agent.application.ports import PersonaSource, TrioRetriever
from retail_agent.application.tracing import (
    SpanKind,
    Trace,
    TraceStore,
    collecting,
    span,
)
from retail_agent.application.tracing import active as _active_trace
from retail_agent.domain.access import User, UserId
from retail_agent.domain.knowledge import ScoredTrio
from retail_agent.domain.privacy import PseudonymVault
from retail_agent.domain.reports import ConversationId
from retail_agent.shared.errors import AgentError, ExternalServiceError
from retail_agent.shared.ids import new_id
from retail_agent.shared.tracing import trace_scope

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
    # Anything the output scrubber had to hide. Should always be empty.
    redactions: tuple[str, ...] = ()
    # Ties this reply to its log lines and trace.
    trace_id: str | None = None
    trace: Trace | None = None
    # Preferences picked up from habits while answering, e.g. ("table format",).
    learned: tuple[str, ...] = ()

    @property
    def sql(self) -> list[str]:
        return [o.sql for o in self.outcomes if o.sql]


@dataclass
class AgentSession:
    """What the agent keeps between questions in one chat."""

    user: User
    vault: PseudonymVault = field(default_factory=PseudonymVault)
    memory: ConversationMemory = field(default_factory=ConversationMemory)
    conversation_id: ConversationId = field(default_factory=lambda: ConversationId(new_id("conv")))

    def start_new_conversation(self) -> None:
        """Forget the chat so far. Pseudonyms stay valid, so old ids still work."""
        self.memory.clear()
        self.conversation_id = ConversationId(new_id("conv"))


class AgentState(TypedDict, total=False):
    question: str
    session: AgentSession
    verdict: GuardVerdict
    plan: Plan
    # Golden Bucket trios similar to the question, used as examples.
    examples: list[ScoredTrio]
    # The steps as they stand now. Repairs replace entries here.
    steps: list[QueryStep]
    outcomes: list[ToolOutcome]
    repairs: int
    # Indexes of empty results the repair step confirmed are genuinely empty.
    accepted: list[int]
    answer: str
    status: ReplyStatus


class Node(Protocol):
    def __call__(self, state: AgentState) -> AgentState: ...


Route = Literal["continue", "stop"]
ReviewRoute = Literal["answer", "repair", "stop"]

MAX_REPAIRS = 2
# A repair is only worth it if there's still a call left for the answer after it.
CALLS_NEEDED_FOR_REPAIR = 2
ANSWER_CONTEXT_TURNS = 2
# Replies worth remembering for follow-ups. Blocked and failed questions aren't.
_REMEMBERED = frozenset({"answered", "clarify", "declined", "refused"})


class AnalyticsAgent:
    def __init__(
        self,
        *,
        llm: BudgetedLLM,
        tools: AnalyticsTools,
        guard: InputGuard | None = None,
        scrubber: OutputScrubber | None = None,
        today: Callable[[], date] = date.today,
        traces: TraceStore | None = None,
        retriever: TrioRetriever | None = None,
        examples_k: int = 3,
        preferences: Preferences | None = None,
        persona: PersonaSource | None = None,
    ) -> None:
        self._llm = llm
        self._tools = tools
        self._guard = guard or InputGuard()
        self._scrubber = scrubber or OutputScrubber()
        self._today = today
        self._traces = traces
        self._retriever = retriever
        self._examples_k = examples_k
        self._preferences = preferences
        self._persona = persona
        self._graph = self._build()

    # --- Wiring ---

    def _build(self) -> CompiledStateGraph[AgentState, None, AgentState, AgentState]:
        graph = StateGraph(AgentState)
        graph.add_node("guard", self._timed("guard", self.guard_node))
        graph.add_node("plan", self._timed("plan", self.plan_node))
        graph.add_node("execute", self._timed("execute", self.execute_node))
        graph.add_node("review", self._timed("review", self.review_node))
        graph.add_node("repair", self._timed("repair", self.repair_node))
        graph.add_node("answer", self._timed("answer", self.answer_node))

        graph.add_edge(START, "guard")
        graph.add_conditional_edges("guard", self._route, {"continue": "plan", "stop": END})
        graph.add_conditional_edges("plan", self._route, {"continue": "execute", "stop": END})
        graph.add_edge("execute", "review")
        graph.add_conditional_edges(
            "review", self._after_review, {"answer": "answer", "repair": "repair", "stop": END}
        )
        graph.add_edge("repair", "review")
        graph.add_edge("answer", END)
        return graph.compile()

    @staticmethod
    def _timed(name: str, node: "Node") -> "Node":
        """Wrap a node so each run of it shows up as a step in the trace."""

        def run(state: AgentState) -> AgentState:
            with span(SpanKind.STEP, name):
                return node(state)

        return run

    @staticmethod
    def _route(state: AgentState) -> Route:
        # A node that has decided the reply sets "status"; that ends the run.
        return "stop" if "status" in state else "continue"

    def _after_review(self, state: AgentState) -> ReviewRoute:
        if "status" in state:
            return "stop"
        return "repair" if self._next_to_repair(state) is not None else "answer"

    def _next_to_repair(self, state: AgentState) -> int | None:
        if state.get("repairs", 0) >= MAX_REPAIRS:
            return None
        if self._llm.usage.remaining < CALLS_NEEDED_FOR_REPAIR:
            return None
        accepted = set(state.get("accepted", []))
        for index, outcome in enumerate(state["outcomes"]):
            if outcome.status is ToolStatus.FIXABLE:
                return index
            if outcome.is_empty and index not in accepted:
                return index
        return None

    # --- Entry point ---

    def ask(self, question: str, session: AgentSession) -> AgentReply:
        with trace_scope() as trace_id:
            trace = Trace(
                id=trace_id,
                user_id=session.user.id,
                conversation_id=session.conversation_id,
                question=question,
                started_at=datetime.now().astimezone(),
            )
            logger.info("question received", extra={"user": session.user.id})
            start = time.perf_counter()
            with collecting(trace):
                reply = self._ask(question, session, trace_id)
            trace.duration_ms = round((time.perf_counter() - start) * 1000, 1)
            trace.status = reply.status.value
            trace.answer = reply.text
            self._save(trace)
            reply = replace(reply, trace=trace, learned=self._learn(question, session, reply))
            logger.info(
                "question finished",
                extra={
                    "status": reply.status.value,
                    "llm_calls": trace.llm_calls,
                    "duration_ms": trace.duration_ms,
                },
            )
            return reply

    def _learn(self, question: str, session: AgentSession, reply: AgentReply) -> tuple[str, ...]:
        """Count hints like "as a table" in real questions. Never fails the answer."""
        if self._preferences is None or reply.status is not ReplyStatus.ANSWERED:
            return ()
        try:
            return tuple(self._preferences.observe(session.user.id, question))
        except Exception:
            logger.exception("couldn't update preferences")
            return ()

    def _save(self, trace: Trace) -> None:
        if self._traces is None:
            return
        try:
            # Scrubbed like the answers are, in case a question had an email or phone in it.
            self._traces.save(trace.redacted(lambda text: self._scrubber.scrub(text).text))
        except Exception:
            # Losing a trace is bad, but not worth failing the person's question over.
            logger.exception("couldn't save trace %s", trace.id)

    def _ask(self, question: str, session: AgentSession, trace_id: str) -> AgentReply:
        usage = self._llm.start_question()
        try:
            # invoke() is typed as returning a plain dict; it's our state shape.
            state = cast(AgentState, self._graph.invoke({"question": question, "session": session}))
        except AgentError as error:
            logger.warning("question failed: %s", error.detail or error)
            trace = _active_trace()
            if trace is not None:
                trace.error = f"{type(error).__name__}: {error.detail or error}"
            return AgentReply(
                error.user_message, ReplyStatus.FAILED, usage=usage, trace_id=trace_id
            )

        # Every reply goes through the scrubber, whichever path produced it.
        scrubbed = self._scrubber.scrub(state.get("answer", ""))
        if scrubbed.changed:
            logger.warning("output scrubber hid %s", ", ".join(scrubbed.redactions))
        reply = AgentReply(
            text=scrubbed.text,
            status=state.get("status", ReplyStatus.ANSWERED),
            outcomes=tuple(state.get("outcomes", [])),
            usage=usage,
            guard=state.get("verdict"),
            plan=state.get("plan"),
            redactions=scrubbed.redactions,
            trace_id=trace_id,
        )
        if reply.status.value in _REMEMBERED:
            steps = state.get("steps") or (reply.plan.steps if reply.plan else [])
            session.memory.remember(
                Turn(
                    question=question,
                    answer=reply.text,
                    queries=tuple(s.model_dump_json(exclude_none=True) for s in steps),
                )
            )
        return reply

    # --- Nodes ---

    def guard_node(self, state: AgentState) -> AgentState:
        verdict = self._guard.check(state["question"], state["session"].user)
        if verdict.allowed:
            return {"verdict": verdict}
        logger.info("guard blocked a question", extra={"category": verdict.category})
        return {"verdict": verdict, "answer": verdict.message, "status": ReplyStatus.BLOCKED}

    def plan_node(self, state: AgentState) -> AgentState:
        session = state["session"]
        examples = self._recall(state["question"])
        system = prompts.planner_prompt(
            menu=self._tools.describe_schema(),
            user=session.user,
            today=self._today(),
            max_steps=MAX_STEPS,
            examples=examples,
        )
        request = LLMRequest(
            system=system,
            messages=(*session.memory.as_messages(), LLMMessage("user", state["question"])),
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
            return {"plan": plan, "examples": examples, "answer": reply, "status": status}
        return {"plan": plan, "examples": examples}

    def execute_node(self, state: AgentState) -> AgentState:
        session = state["session"]
        steps = list(state["plan"].steps)
        outcomes = [self._run_step(step, session) for step in steps]
        return {"steps": steps, "outcomes": outcomes, "repairs": 0, "accepted": []}

    def review_node(self, state: AgentState) -> AgentState:
        outcomes = state["outcomes"]
        refused = next((o for o in outcomes if o.status is ToolStatus.REFUSED), None)
        if refused:
            return {"answer": refused.user_message, "status": ReplyStatus.REFUSED}
        if self._next_to_repair(state) is not None:
            return {}
        if not any(o.ok for o in outcomes):
            return {"answer": self._failure_message(outcomes), "status": ReplyStatus.FAILED}
        return {}

    def repair_node(self, state: AgentState) -> AgentState:
        index = self._next_to_repair(state)
        assert index is not None  # the router only sends us here when there's work
        session = state["session"]
        steps = list(state["steps"])
        outcomes = list(state["outcomes"])
        failed = outcomes[index]
        problem = (
            failed.error_for_model
            if failed.status is ToolStatus.FIXABLE
            else "The query ran but returned no rows."
        )
        system = prompts.repair_prompt(
            menu=self._tools.describe_schema(), user=session.user, today=self._today()
        )
        message = prompts.repair_message(
            state["question"], steps[index].model_dump_json(exclude_none=True), problem
        )
        request = LLMRequest(
            system=system,
            messages=(LLMMessage("user", message),),
            response_schema=Repair,
            purpose="repair",
        )
        try:
            repair = self._llm.generate(request).parse(Repair)
        except ExternalServiceError as error:
            if not any(o.ok for o in outcomes):
                raise
            # Other steps worked, so carry on with what we have.
            self._note_llm_failure("repair", error)
            return {"repairs": MAX_REPAIRS}
        repairs = state.get("repairs", 0) + 1
        logger.info(
            "repaired step %d", index, extra={"give_up": repair.give_up, "problem": problem}
        )

        if repair.give_up or repair.step is None:
            if failed.is_empty:
                return {"repairs": repairs, "accepted": [*state.get("accepted", []), index]}
            # Can't be fixed. Leave it failed and stop trying.
            return {"repairs": MAX_REPAIRS}

        steps[index] = repair.step
        outcomes[index] = self._run_step(repair.step, session)
        return {"steps": steps, "outcomes": outcomes, "repairs": repairs}

    def answer_node(self, state: AgentState) -> AgentState:
        results = [o.for_model() for o in state["outcomes"]]
        request = LLMRequest(
            system=prompts.answer_prompt(
                today=self._today(),
                examples=state.get("examples", []),
                preferences=self._preferences_for(state["session"].user.id),
                persona=self._persona.current() if self._persona else None,
            ),
            messages=(
                # The last couple of turns, so a follow-up like "and by month?" reads naturally.
                *state["session"].memory.as_messages(ANSWER_CONTEXT_TURNS),
                LLMMessage("user", prompts.results_message(state["question"], results)),
            ),
            temperature=0.2,
            purpose="answer",
        )
        try:
            text = self._llm.generate(request).text.strip()
        except ExternalServiceError as error:
            self._note_llm_failure("answer", error)
            text = plain_answer(state["steps"], state["outcomes"])
        return {"answer": text, "status": ReplyStatus.ANSWERED}

    # --- Helpers ---

    @staticmethod
    def _note_llm_failure(purpose: str, error: AgentError) -> None:
        """The person still gets an answer, but it should show up in /trace and /stats."""
        logger.warning("%s call failed, using the results as they are: %s", purpose, error.detail)
        trace = _active_trace()
        if trace is not None:
            trace.error = f"{type(error).__name__}: {error.detail or error}"

    def _preferences_for(self, user_id: UserId) -> str:
        if self._preferences is None:
            return ""
        try:
            return self._preferences.for_user(user_id).as_instructions()
        except Exception:
            logger.exception("couldn't load preferences, answering with defaults")
            return ""

    def _recall(self, question: str) -> list[ScoredTrio]:
        """The closest Golden Bucket trios. Never fails the question: no examples is fine."""
        if self._retriever is None or self._examples_k == 0:
            return []
        with span(SpanKind.STEP, "retrieve") as details:
            try:
                found = self._retriever.similar(question, self._examples_k)
            except Exception as error:
                logger.warning("trio retrieval failed: %s", error)
                details.update(_failed=True, _error=str(error))
                return []
            details["trios"] = [f"{f.trio.id} ({f.score:.2f})" for f in found]
        return found

    def _run_step(self, step: QueryStep, session: AgentSession) -> ToolOutcome:
        with span(SpanKind.QUERY, step.tool, purpose=step.purpose) as details:
            outcome = self._call_tool(step, session)
            details.update(status=outcome.status.value, sql=outcome.sql)
            if outcome.result is not None:
                details.update(
                    rows=outcome.result.row_count,
                    bytes=outcome.result.bytes_processed,
                    truncated=outcome.result.truncated,
                    job_id=outcome.result.job_id,
                )
            if not outcome.ok:
                details["_failed"] = True
                details["_error"] = outcome.error_for_model or outcome.user_message
        return outcome

    def _call_tool(self, step: QueryStep, session: AgentSession) -> ToolOutcome:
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
