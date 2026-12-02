"""Report commands for the chat: save, list, read and delete reports.

Deleting is the one thing in the agent that can't be undone, so the flow is
deliberately strict:

1. The exact list of reports that would be deleted is shown, with ids, titles
   and dates, in a red panel that says there's no undo.
2. The very next line must be the confirmation phrase, e.g. ``delete 3 reports``.
   It includes the count so nobody confirms on autopilot.
3. Anything else, including "yes", Ctrl-C or waiting past the expiry, cancels
   and deletes nothing.
"""

import contextlib
from dataclasses import dataclass

from rich.console import Group
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from retail_agent.application.ports import ReportRepository
from retail_agent.application.reports.delete_reports import DeleteReports
from retail_agent.application.reports.intents import (
    DeleteIntent,
    DeleteTarget,
    UnclearDelete,
    parse_delete,
    parse_save,
)
from retail_agent.application.reports.save_report import SaveReport
from retail_agent.domain.reports import ConfirmationMismatchError, DeletionRequest, ReportId
from retail_agent.interfaces.cli.chat import ChatLoop
from retail_agent.shared.errors import AgentError


@dataclass
class ReportCommands:
    loop: ChatLoop
    saver: SaveReport
    repository: ReportRepository
    deleter: DeleteReports

    def install(self) -> None:
        self.loop.add_command("/save", "save the last answer as a report [title]", self.save)
        self.loop.add_command("/reports", "list your saved reports", self.list)
        self.loop.add_command("/report", "show one report: /report <id>", self.show)
        self.loop.add_command(
            "/delete",
            "delete reports: /delete about <name> | conversation | all | <ids>",
            self.delete_command,
        )
        self.loop.interceptors.append(self.intercept)

    def intercept(self, line: str) -> bool:
        save = parse_save(line)
        if save is not None:
            self.save(save.title or "")
            return True
        delete = parse_delete(line)
        if delete is None:
            return False
        if isinstance(delete, UnclearDelete):
            self._explain_delete()
        else:
            self.delete(delete)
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
            table.add_row(r.id, r.title, f"{r.created_at.astimezone():%d %b %Y %H:%M}", about)
        self.loop.console.print(table)

    def show(self, report_id: str) -> None:
        report = self.repository.get(ReportId(report_id.strip())) if report_id.strip() else None
        if report is None or not report.is_owned_by(self.loop.session.user):
            # Same message either way, so you can't probe for other people's report ids.
            self.loop.console.print("[yellow]I couldn't find a report of yours with that id.[/]")
            return
        self.loop.console.print(Panel(Markdown(report.body), border_style="cyan"))

    # --- Deleting ---

    def delete_command(self, argument: str) -> None:
        intent = self._intent_from_command(argument.strip())
        if intent is None:
            self._explain_delete()
        else:
            self.delete(intent)

    @staticmethod
    def _intent_from_command(argument: str) -> DeleteIntent | None:
        """/delete about Levi's | /delete conversation | /delete all | /delete rpt_..."""
        if not argument:
            return None
        first, _, rest = argument.partition(" ")
        first = first.lower()
        if first in ("conversation", "chat", "this"):
            return DeleteIntent(DeleteTarget.CONVERSATION)
        if argument.lower() == "all":
            return DeleteIntent(DeleteTarget.ALL)
        if first.startswith("rpt_"):
            parsed = parse_delete(f"delete reports {argument}")
            return parsed if isinstance(parsed, DeleteIntent) else None
        topic = rest.strip() if first in ("about", "mentioning") else argument
        return DeleteIntent(DeleteTarget.MENTIONING, entity=topic) if topic else None

    def delete(self, intent: DeleteIntent) -> None:
        session = self.loop.session
        console = self.loop.console
        try:
            request = self.deleter.preview(session.user, intent, session.conversation_id)
        except AgentError as error:
            console.print(f"[yellow]{error.user_message}[/]")
            return

        console.print(self._preview_panel(request))
        try:
            typed = self.loop.read_line("[bold red]confirm>[/] ")
        except (EOFError, KeyboardInterrupt):
            typed = ""

        if typed.strip().casefold() != request.confirmation_phrase:
            self._cancel(request)
            console.print("Cancelled. Nothing was deleted.")
            return
        try:
            result = self.deleter.confirm(request, user=session.user, typed=typed)
        except ConfirmationMismatchError:
            console.print("Cancelled. Nothing was deleted.")
            return
        except AgentError as error:
            console.print(f"[yellow]{error.user_message}[/]")
            return
        console.print(f"[bold]{result.message}[/]")

    def _preview_panel(self, request: DeletionRequest) -> Panel:
        table = Table(show_edge=False, pad_edge=False)
        table.add_column("Id", style="cyan")
        table.add_column("Title")
        table.add_column("Saved")
        reports = {r.id: r for r in self.repository.list_for_owner(self.loop.session.user.id)}
        for report_id, title in zip(request.report_ids, request.report_titles, strict=True):
            saved = reports[report_id].created_at if report_id in reports else None
            table.add_row(report_id, title, f"{saved.astimezone():%d %b %Y %H:%M}" if saved else "")

        noun = "report" if request.count == 1 else "reports"
        expires = request.expires_at.astimezone()  # local time, not UTC
        return Panel(
            Group(
                Text.from_markup(
                    f"This will [bold]permanently delete {request.count} {noun}[/] "
                    f"({request.criteria}). There's no undo.\n"
                ),
                table,
                Text.from_markup(
                    f"\nTo go ahead, type exactly: [bold]{request.confirmation_phrase}[/]\n"
                    f"Anything else cancels. This expires at {expires:%H:%M}."
                ),
            ),
            title="Delete reports",
            border_style="red",
        )

    def _cancel(self, request: DeletionRequest) -> None:
        # If it already expired there's nothing to cancel, and nothing was deleted either way.
        with contextlib.suppress(AgentError):
            self.deleter.cancel(request, user=self.loop.session.user)

    def _explain_delete(self, _: str = "") -> None:
        self.loop.console.print(
            "I'm not sure which reports you mean, so I haven't deleted anything. You can say:\n"
            "  • delete all reports mentioning Levi's\n"
            "  • delete the reports from this conversation\n"
            "  • delete all my reports\n"
            "  • delete report rpt_0123456789ab\n"
            "Type /reports to see your reports and their ids."
        )
