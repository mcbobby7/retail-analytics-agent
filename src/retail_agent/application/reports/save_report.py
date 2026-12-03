"""Saving the last answer as a report.

One LLM call turns the answer and its (already masked) data into a short
report: a title, a summary, the key insights and suggested action items. It
also lists the entities the report is about (brands, categories...), which is
what "delete all reports mentioning X" searches on later.

Entities are also collected straight from the data (brand and category values
in the results, filter values in the queries), so finding reports doesn't
depend on the model remembering to list them.

If the LLM call fails, the report is still saved from the answer as it was,
just without the extra structure. Losing someone's work because a summary
couldn't be written would be the wrong trade-off.
"""

import logging
from collections.abc import Callable, Iterable
from datetime import UTC, datetime

from pydantic import BaseModel, Field

from retail_agent.application.agent.graph import AgentReply, ReplyStatus
from retail_agent.application.agent.prompts import persona_section
from retail_agent.application.agent.scrubber import OutputScrubber
from retail_agent.application.budget import BudgetedLLM
from retail_agent.application.llm import LLMRequest
from retail_agent.application.ports import PersonaSource, ReportRepository
from retail_agent.domain.access import User
from retail_agent.domain.reports import ConversationId, Report
from retail_agent.domain.reports.report import MAX_TITLE_LENGTH
from retail_agent.shared.errors import AgentError, NotFoundError

logger = logging.getLogger(__name__)

# Result columns whose values name things a report can be "about".
ENTITY_COLUMNS = frozenset(
    {"brand", "category", "department", "name", "country", "state", "city", "traffic_source"}
)
MAX_ENTITIES = 50

REPORT_PROMPT = """\
Turn this analysis into a short report for an executive. Use only what's in the answer and
the data below; never add numbers that aren't there.

- title: under 80 characters, specific (e.g. "Levi's revenue by category, Q3 2026").
- summary: two or three sentences with the main finding.
- insights: 2 to 5 bullet points, each with a concrete number.
- action_items: 0 to 4 practical next steps the data supports. Leave empty if none.
- entities: every brand, category, department, product, country or state the report is
  about, spelled exactly as in the data.
"""


class ReportDraft(BaseModel):
    title: str = Field(max_length=MAX_TITLE_LENGTH)
    summary: str
    insights: list[str] = Field(default_factory=list, max_length=8)
    action_items: list[str] = Field(default_factory=list, max_length=6)
    entities: list[str] = Field(default_factory=list, max_length=MAX_ENTITIES)


def entities_from_reply(reply: AgentReply) -> set[str]:
    """Brands, categories etc. that appear in the data or the filters behind an answer."""
    found: set[str] = set()
    for outcome in reply.outcomes:
        if outcome.result is None:
            continue
        for row in outcome.result.as_dicts():
            for column, value in row.items():
                if column.lower() in ENTITY_COLUMNS and isinstance(value, str) and value.strip():
                    found.add(value.strip())
    if reply.plan is not None:
        for step in reply.plan.steps:
            if step.metrics_query is None:
                continue
            for f in step.metrics_query.filters:
                found.update(str(v) for v in f.values if isinstance(v, str))
    return found


def _bullets(items: Iterable[str]) -> str:
    return "\n".join(f"- {item.strip()}" for item in items if item.strip())


class SaveReport:
    def __init__(
        self,
        *,
        llm: BudgetedLLM,
        repository: ReportRepository,
        scrubber: OutputScrubber | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        persona: PersonaSource | None = None,
    ) -> None:
        self._llm = llm
        self._persona = persona
        self._repository = repository
        self._scrubber = scrubber or OutputScrubber()
        self._now = now

    def save(
        self,
        *,
        user: User,
        conversation_id: ConversationId,
        question: str,
        reply: AgentReply | None,
        title: str | None = None,
    ) -> Report:
        if reply is None or reply.status is not ReplyStatus.ANSWERED:
            raise NotFoundError(
                "no answered question to save",
                user_message="There's no answer to save yet. Ask a question first, then save it.",
            )
        draft = self._draft(question, reply)
        final_title = (title or draft.title or question).strip()[:MAX_TITLE_LENGTH]
        created = self._now()
        body = self._body(final_title, draft, question, reply, user, created)
        entities = (entities_from_reply(reply) | set(draft.entities)) - {""}

        report = Report.create(
            owner=user,
            conversation_id=conversation_id,
            title=final_title,
            body=self._scrubber.scrub(body).text,
            created_at=created,
            mentioned_entities=sorted(entities)[:MAX_ENTITIES],
        )
        self._repository.add(report)
        logger.info("saved report %s", report.id, extra={"entities": len(entities)})
        return report

    def _draft(self, question: str, reply: AgentReply) -> ReportDraft:
        data = "\n\n".join(o.for_model() for o in reply.outcomes if o.ok)
        message = f"Question: {question}\n\nAnswer:\n{reply.text}\n\nData:\n{data or '(none)'}"
        self._llm.start_question()
        try:
            response = self._llm.generate(
                LLMRequest.ask(
                    REPORT_PROMPT
                    + persona_section(self._persona.current() if self._persona else None),
                    message,
                    response_schema=ReportDraft,
                    purpose="report",
                )
            )
            return response.parse(ReportDraft)
        except AgentError as error:
            logger.warning("couldn't draft the report, saving the plain answer: %s", error)
            return ReportDraft(title=question[:80], summary=reply.text)

    @staticmethod
    def _body(
        title: str,
        draft: ReportDraft,
        question: str,
        reply: AgentReply,
        user: User,
        created: datetime,
    ) -> str:
        parts = [
            f"# {title}",
            f"_Saved by {user.display_name} on {created:%d %b %Y}, "
            f'from the question: "{question}"_',
            "## Summary",
            draft.summary.strip(),
        ]
        if draft.insights:
            parts += ["## Key insights", _bullets(draft.insights)]
        if draft.action_items:
            parts += ["## Action items", _bullets(draft.action_items)]
        if draft.summary.strip() != reply.text.strip():
            parts += ["## Full answer", reply.text.strip()]
        return "\n\n".join(parts) + "\n"
