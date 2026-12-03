"""Preferences and feedback in the chat."""

from collections.abc import Iterator

from rich.console import Console

from retail_agent.application.agent.graph import AgentReply, AgentSession, ReplyStatus
from retail_agent.application.personalization.service import Preferences
from retail_agent.domain.access import User
from retail_agent.domain.personalization import AnalysisDepth, AnswerFormat
from retail_agent.infrastructure.persistence.preference_store import SqlitePreferenceStore
from retail_agent.infrastructure.persistence.sqlite import open_database
from retail_agent.interfaces.cli.chat import ChatLoop
from retail_agent.interfaces.cli.preferences import PreferenceCommands

SAM = User.manager("denim", "Sam Rivera", ["Levi's"])


class RecordingAgent:
    def __init__(self, reply: AgentReply | None = None) -> None:
        self.questions: list[str] = []
        self.reply = reply or AgentReply("Jeans did well.", ReplyStatus.ANSWERED, trace_id="trc_1")

    def ask(self, question: str, session: AgentSession) -> AgentReply:
        self.questions.append(question)
        return self.reply


def run(
    lines: list[str], agent: RecordingAgent | None = None
) -> tuple[str, Preferences, RecordingAgent]:
    agent = agent or RecordingAgent()
    feed: Iterator[str] = iter(lines)
    console = Console(record=True, width=120, force_terminal=False)

    def read(_: str) -> str:
        try:
            return next(feed)
        except StopIteration:
            raise EOFError from None

    prefs = Preferences(SqlitePreferenceStore(open_database(":memory:")))
    loop = ChatLoop(agent, AgentSession(SAM), console, read=read)
    PreferenceCommands(loop, prefs).install()
    loop.run()
    return console.export_text(), prefs, agent


def test_saying_a_preference_saves_it_without_asking_the_agent() -> None:
    text, prefs, agent = run(["From now on, use tables"])

    assert "Got it, table format from now on" in text
    assert prefs.for_user(SAM.id).answer_format is AnswerFormat.TABLE
    assert agent.questions == []


def test_a_question_after_the_preference_still_gets_answered() -> None:
    _, prefs, agent = run(["From now on use tables, and show revenue by month"])

    assert prefs.for_user(SAM.id).answer_format is AnswerFormat.TABLE
    assert agent.questions == ["show revenue by month"]


def test_bad_with_a_reason_adjusts() -> None:
    text, prefs, _ = run(["Revenue?", "/bad too long"])

    assert "keep that in mind" in text
    assert prefs.for_user(SAM.id).depth is AnalysisDepth.BRIEF


def test_bad_without_a_reason_asks_what_was_off() -> None:
    text, _, _ = run(["Revenue?", "/bad"])

    assert "/bad too long" in text


def test_rating_before_any_answer() -> None:
    text, _, _ = run(["/good"])

    assert "Nothing to rate yet" in text


def test_prefs_shows_and_resets() -> None:
    text, prefs, _ = run(["I prefer bullet points", "/prefs", "/prefs reset"])

    assert "Format    bullets" in text
    assert "back to the defaults" in text
    assert prefs.for_user(SAM.id).answer_format is AnswerFormat.AUTO


def test_learned_habits_are_announced() -> None:
    reply = AgentReply("ok", ReplyStatus.ANSWERED, learned=("table format",))

    text, _, _ = run(["revenue as a table"], RecordingAgent(reply))

    assert "You've asked for table format a few times now" in text


def test_good_puts_the_answer_forward_as_a_draft() -> None:
    from retail_agent.application.agent.tools import ToolOutcome, ToolStatus
    from retail_agent.application.knowledge.drafts import DraftTrios
    from retail_agent.domain.knowledge import Trio

    saved: list[Trio] = []

    class Store:
        def add(self, trio: Trio) -> None:
            saved.append(trio)

    answer = AgentReply(
        "Jeans did well.",
        ReplyStatus.ANSWERED,
        outcomes=(ToolOutcome("query_metrics", ToolStatus.OK, sql="SELECT 1"),),
    )
    feed = iter(["Revenue by category?", "/good"])
    console = Console(record=True, width=120, force_terminal=False)

    def read(_: str) -> str:
        try:
            return next(feed)
        except StopIteration:
            raise EOFError from None

    loop = ChatLoop(RecordingAgent(answer), AgentSession(SAM), console, read=read)
    prefs = Preferences(SqlitePreferenceStore(open_database(":memory:")))
    PreferenceCommands(loop, prefs, DraftTrios(Store())).install()
    loop.run()

    assert "put it forward as an example" in console.export_text()
    assert [t.question for t in saved] == ["Revenue by category?"]


def test_persona_command_shows_the_house_style() -> None:
    from retail_agent.domain.personalization import Persona

    class Source:
        last_error = "YAMLError: bad indent"

        def current(self) -> Persona:
            return Persona(
                name="Exec",
                tone="calm",
                instructions="Be brief.",
                version=4,
                updated_by="CEO office",
            )

    feed = iter(["/persona"])
    console = Console(record=True, width=120, force_terminal=False)

    def read(_: str) -> str:
        try:
            return next(feed)
        except StopIteration:
            raise EOFError from None

    loop = ChatLoop(RecordingAgent(), AgentSession(SAM), console, read=read)
    prefs = Preferences(SqlitePreferenceStore(open_database(":memory:")))
    PreferenceCommands(loop, prefs, persona=Source()).install()
    loop.run()

    text = console.export_text()
    assert "Exec (version 4, edited by CEO office)" in text
    assert "Tone: calm" in text
    assert "bad indent" in text
