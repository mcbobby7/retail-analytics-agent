"""The report commands in the chat."""

from collections.abc import Iterator
from datetime import UTC, datetime

from rich.console import Console

from retail_agent.application.agent.graph import AgentReply, AgentSession, ReplyStatus
from retail_agent.application.budget import BudgetedLLM
from retail_agent.application.reports.delete_reports import DeleteReports
from retail_agent.application.reports.save_report import SaveReport
from retail_agent.domain.access import User
from retail_agent.domain.reports import ConversationId, Report
from retail_agent.infrastructure.persistence.report_repository import SqliteReportRepository
from retail_agent.infrastructure.persistence.sqlite import open_database
from retail_agent.interfaces.cli.chat import ChatLoop
from retail_agent.interfaces.cli.reports import ReportCommands
from tests.unit.application.agent.fakes import ScriptedLLM

SAM = User.manager("denim", "Sam Rivera", ["Levi's"])
NOW = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
DRAFT = {"title": "Levi's check", "summary": "All good.", "insights": [], "entities": ["Levi's"]}


class FakeAgent:
    def __init__(self) -> None:
        self.questions: list[str] = []

    def ask(self, question: str, session: AgentSession) -> AgentReply:
        self.questions.append(question)
        return AgentReply("Levi's made $1,200.", ReplyStatus.ANSWERED)


def chat(
    lines: list[str], repo: SqliteReportRepository | None = None
) -> tuple[str, FakeAgent, SqliteReportRepository]:
    repo = repo or SqliteReportRepository(open_database(":memory:"))
    llm = BudgetedLLM(ScriptedLLM([DRAFT] * 5), max_calls=5)
    saver = SaveReport(llm=llm, repository=repo, now=lambda: NOW)
    feed: Iterator[str] = iter(lines)
    console = Console(record=True, width=120, force_terminal=False)

    def read(_: str) -> str:
        try:
            return next(feed)
        except StopIteration:
            raise EOFError from None

    agent = FakeAgent()
    loop = ChatLoop(agent, AgentSession(SAM), console, read=read)
    ReportCommands(loop, saver, repo, DeleteReports(repo, now=lambda: NOW)).install()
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


# --- Deleting ---

SAVE_TWO = ["Levi's revenue?", "save that", "Levi's again?", "/save Second one"]


def test_delete_shows_the_exact_list_then_deletes_on_the_typed_phrase() -> None:
    text, agent, repo = chat(
        [*SAVE_TWO, "delete all reports mentioning Levi's", "delete 2 reports"]
    )

    assert repo.list_for_owner(SAM.id) == []
    preview = text.split("Delete reports")[1]
    assert "permanently delete 2 reports" in preview
    assert "reports mentioning Levi's" in preview
    assert "Levi's check" in preview and "Second one" in preview
    assert "type exactly: delete 2 reports" in preview
    assert "Deleted 2 reports. This can't be undone." in text
    assert agent.questions == ["Levi's revenue?", "Levi's again?"]  # never sent to the agent


def test_yes_is_not_enough() -> None:
    text, _, repo = chat([*SAVE_TWO, "delete all reports mentioning Levi's", "yes"])

    assert len(repo.list_for_owner(SAM.id)) == 2
    assert "Cancelled. Nothing was deleted." in text


def test_ctrl_d_at_the_confirmation_cancels() -> None:
    text, _, repo = chat([*SAVE_TWO, "delete all my reports"])

    assert len(repo.list_for_owner(SAM.id)) == 2
    assert "Cancelled. Nothing was deleted." in text


def test_delete_command_forms() -> None:
    _, _, repo = chat([*SAVE_TWO, "/delete about Levi's", "delete 2 reports"])
    assert repo.list_for_owner(SAM.id) == []

    _, _, repo = chat([*SAVE_TWO, "/delete conversation", "delete 2 reports"])
    assert repo.list_for_owner(SAM.id) == []

    _, _, repo = chat([*SAVE_TWO, "/delete all", "delete 2 reports"])
    assert repo.list_for_owner(SAM.id) == []


def test_delete_by_id_only_touches_that_report() -> None:
    repo = SqliteReportRepository(open_database(":memory:"))
    keep, gone = (
        Report.create(
            owner=SAM,
            conversation_id=ConversationId("c"),
            title=title,
            body="Numbers.",
            created_at=NOW,
        )
        for title in ("Keep me", "Delete me")
    )
    repo.add(keep)
    repo.add(gone)

    text, _, repo = chat([f"delete report {gone.id}", "delete 1 report"], repo=repo)

    assert [r.title for r in repo.list_for_owner(SAM.id)] == ["Keep me"]
    assert "Deleted 1 report." in text


def test_nothing_to_delete_is_explained() -> None:
    text, _, _ = chat(["delete all reports mentioning Nike"])

    assert "You don't have any reports mentioning Nike" in text
    assert "Delete reports" not in text


def test_vague_delete_requests_get_examples_and_delete_nothing() -> None:
    text, agent, repo = chat([*SAVE_TWO, "delete some of my reports", "/delete"])

    assert len(repo.list_for_owner(SAM.id)) == 2
    assert text.count("I'm not sure which reports you mean") == 2
    assert agent.questions == ["Levi's revenue?", "Levi's again?"]
