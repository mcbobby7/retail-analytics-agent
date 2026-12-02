"""Report commands for the chat: save the last answer, list and read reports."""

from dataclasses import dataclass

from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table

from retail_agent.application.ports import ReportRepository
from retail_agent.application.reports.intents import parse_save
from retail_agent.application.reports.save_report import SaveReport
from retail_agent.domain.reports import ReportId
from retail_agent.interfaces.cli.chat import ChatLoop
from retail_agent.shared.errors import AgentError


@dataclass
class ReportCommands:
    loop: ChatLoop
    saver: SaveReport
    repository: ReportRepository

    def install(self) -> None:
        self.loop.add_command("/save", "save the last answer as a report [title]", self.save)
        self.loop.add_command("/reports", "list your saved reports", self.list)
        self.loop.add_command("/report", "show one report: /report <id>", self.show)
        self.loop.interceptors.append(self.intercept)

    def intercept(self, line: str) -> bool:
        intent = parse_save(line)
        if intent is None:
            return False
        self.save(intent.title or "")
        return True

    def save(self, title: str) -> None:
        session = self.loop.session
        try:
            with self.loop.console.status("Writing the report...", spinner="dots"):
                report = self.saver.save(
                    user=session.user,
                    conversation_id=session.conversation_id,
                    question=self.loop.last_question,
                    reply=self.loop.last_reply,
                    title=title or None,
                )
        except AgentError as error:
            self.loop.console.print(f"[yellow]{error.user_message}[/]")
            return
        self.loop.console.print(
            f"Saved [bold]{report.title}[/] as [cyan]{report.id}[/]. "
            "Type /reports to see all your reports."
        )

    def list(self, _: str = "") -> None:
        reports = self.repository.list_for_owner(self.loop.session.user.id)
        if not reports:
            self.loop.console.print("[dim]You haven't saved any reports yet.[/]")
            return
        table = Table(title="Your reports", title_justify="left")
        table.add_column("Id", style="cyan")
        table.add_column("Title")
        table.add_column("Saved")
        table.add_column("About")
        for r in reports:
            about = ", ".join(sorted(r.mentioned_entities)[:4])
            table.add_row(r.id, r.title, f"{r.created_at:%d %b %Y %H:%M}", about)
        self.loop.console.print(table)

    def show(self, report_id: str) -> None:
        report = self.repository.get(ReportId(report_id.strip())) if report_id.strip() else None
        if report is None or not report.is_owned_by(self.loop.session.user):
            # Same message either way, so you can't probe for other people's report ids.
            self.loop.console.print("[yellow]I couldn't find a report of yours with that id.[/]")
            return
        self.loop.console.print(Panel(Markdown(report.body), border_style="cyan"))
