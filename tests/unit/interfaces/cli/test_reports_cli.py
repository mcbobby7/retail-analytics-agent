"""The report commands in the chat."""

from collections.abc import Iterator
from datetime import UTC, datetime

from rich.console import Console

from retail_agent.application.agent.graph import AgentReply, AgentSession, ReplyStatus
from retail_agent.application.budget import BudgetedLLM
from retail_agent.application.reports.save_report import SaveReport
from retail_agent.domain.access import User
from retail_agent.infrastructure.persistence.report_repository import SqliteReportRepository
from retail_agent.infrastructure.persistence.sqlite import open_database
from retail_agent.interfaces.cli.chat import ChatLoop
from retail_agent.interfaces.cli.reports import ReportCommands
from tests.unit.application.agent.fakes import ScriptedLLM

SAM = User.manager("denim", "Sam Rivera", ["Levi's"])
DRAFT = {"title": "Levi's check", "summary": "All good.", "insights": [], "entities": ["Levi's"]}


class FakeAgent:
    def __init__(self) -> None:
        self.questions: list[str] = []

    def ask(self, question: str, session: AgentSession) -> AgentReply:
        self.questions.append(question)
        return AgentReply("Levi's made $1,200.", ReplyStatus.ANSWERED)


def chat(lines: list[str]) -> tuple[str, FakeAgent, SqliteReportRepository]:
    repo = SqliteReportRepository(open_database(":memory:"))
    llm = BudgetedLLM(ScriptedLLM([DRAFT, DRAFT]), max_calls=5)
    saver = SaveReport(llm=llm, repository=repo, now=lambda: datetime(2026, 12, 2, tzinfo=UTC))
    feed: Iterator[str] = iter(lines)
    console = Console(record=True, width=120, force_terminal=False)

    def read(_: str) -> str:
        try:
            return next(feed)
        except StopIteration:
            raise EOFError from None

    agent = FakeAgent()
    loop = ChatLoop(agent, AgentSession(SAM), console, read=read)
    ReportCommands(loop, saver, repo).install()
    loop.run()
    return console.export_text(), agent, repo


def test_saying_save_that_saves_the_last_answer_without_asking_the_agent() -> None:
    text, agent, repo = chat(["Levi's revenue?", "save that as a report"])

    assert agent.questions == ["Levi's revenue?"]
    reports = repo.list_for_owner(SAM.id)
    assert [r.title for r in reports] == ["Levi's check"]
    assert f"as {reports[0].id}" in text


def test_save_command_with_a_title() -> None:
    _, _, repo = chat(["Levi's revenue?", "/save My title"])

    assert repo.list_for_owner(SAM.id)[0].title == "My title"


def test_saving_before_asking_anything_explains_why_not() -> None:
    text, _, repo = chat(["/save"])

    assert "There's no answer to save yet" in text
    assert repo.list_for_owner(SAM.id) == []


def test_listing_and_reading_reports() -> None:
    text, _, repo = chat(["/reports", "Levi's revenue?", "/save", "/reports"])
    report = repo.list_for_owner(SAM.id)[0]

    assert "You haven't saved any reports yet" in text
    assert report.id in text.split("Your reports")[1]


def test_reading_an_unknown_report_gives_the_same_message_as_someone_elses() -> None:
    text, _, _ = chat(["/report rpt_doesnotexist", "/report"])

    assert text.count("I couldn't find a report of yours with that id.") == 2
