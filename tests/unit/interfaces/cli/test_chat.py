"""The chat loop, with a fake agent and scripted input."""

from collections.abc import Iterator
from dataclasses import dataclass, field

from rich.console import Console

from retail_agent.application.agent.graph import AgentReply, AgentSession, ReplyStatus
from retail_agent.application.agent.memory import Turn
from retail_agent.application.agent.tools import ToolOutcome, ToolStatus
from retail_agent.application.budget import CallRecord, QuestionUsage
from retail_agent.domain.access import User
from retail_agent.domain.analytics.sql import QueryResult
from retail_agent.interfaces.cli.chat import ChatLoop, footer

SAM = User.manager("denim", "Sam Rivera", ["Levi's", "Wrangler"])


def usage(calls: int) -> QuestionUsage:
    record = CallRecord("plan", "m", 1, 1, 1.0, ("m",))
    return QuestionUsage(5, [record] * calls)


ANSWER = AgentReply(
    text="**Jeans** brought in $1,234.",
    status=ReplyStatus.ANSWERED,
    outcomes=(
        ToolOutcome(
            "query_metrics",
            ToolStatus.OK,
            sql="SELECT SUM(sale_price) AS revenue FROM t",
            result=QueryResult(("revenue",), ((1234.0,),), bytes_processed=512 * 1024**2),
        ),
    ),
    usage=usage(2),
)


@dataclass
class FakeAgent:
    replies: list[AgentReply] = field(default_factory=lambda: [ANSWER])
    questions: list[str] = field(default_factory=list)

    def ask(self, question: str, session: AgentSession) -> AgentReply:
        self.questions.append(question)
        return self.replies.pop(0) if self.replies else ANSWER


def run(lines: list[str], agent: FakeAgent | None = None) -> tuple[str, FakeAgent, ChatLoop]:
    agent = agent or FakeAgent()
    feed: Iterator[str] = iter(lines)
    console = Console(record=True, width=100, force_terminal=False)

    def read(_: str) -> str:
        try:
            return next(feed)
        except StopIteration:
            raise EOFError from None

    loop = ChatLoop(agent, AgentSession(SAM), console, read=read)
    loop.run()
    return console.export_text(), agent, loop


def test_welcome_says_who_you_are_and_what_you_can_see() -> None:
    text, _, _ = run([])

    assert "Hi Sam Rivera" in text
    assert "Levi's" in text and "Wrangler" in text
    assert "Bye!" in text


def test_questions_go_to_the_agent_and_answers_are_rendered() -> None:
    text, agent, _ = run(["What was revenue?", "/exit", "never read"])

    assert agent.questions == ["What was revenue?"]
    assert "Jeans brought in $1,234." in text  # markdown rendered, no asterisks
    assert "2 LLM calls · 1 query · 0.50 GB scanned" in text


def test_blank_lines_are_ignored_and_exit_words_work() -> None:
    _, agent, _ = run(["", "   ", "quit", "Revenue?"])

    assert agent.questions == []


def test_sql_shows_the_queries_behind_the_last_answer() -> None:
    text, _, _ = run(["/sql", "Revenue?", "/sql"])

    assert "No SQL yet" in text
    assert "SELECT SUM(sale_price) AS revenue FROM t" in text


def test_clear_forgets_the_conversation() -> None:
    _, _, loop = run([])
    loop.session.memory.remember(Turn("q", "a"))

    loop._command("/clear")

    assert len(loop.session.memory) == 0


def test_help_whoami_and_unknown_commands() -> None:
    text, agent, _ = run(["/help", "/whoami", "/dance"])

    assert "/sql" in text and "show the SQL" in text
    assert "Sam Rivera (manager), can see: Levi's, Wrangler" in text
    assert "I don't know /dance" in text
    assert agent.questions == []


def test_ctrl_c_leaves_cleanly() -> None:
    console = Console(record=True, width=100, force_terminal=False)

    def interrupted(_: str) -> str:
        raise KeyboardInterrupt

    ChatLoop(FakeAgent(), AgentSession(SAM), console, read=interrupted).run()

    assert "Bye!" in console.export_text()


def test_footer_for_a_reply_without_queries() -> None:
    reply = AgentReply("Which period?", ReplyStatus.CLARIFY, usage=usage(1))

    assert footer(reply) == "1 LLM call"


def test_footer_mentions_cut_off_results() -> None:
    result = QueryResult(("n",), ((1,),), truncated=True)
    reply = AgentReply("x", ReplyStatus.ANSWERED, (ToolOutcome("q", ToolStatus.OK, result=result),))

    assert "cut at the row limit" in footer(reply)
