"""The chat loop: read a question, ask the agent, show the answer nicely.

Anything starting with ``/`` is a command for the CLI itself (help, show the
SQL, clear the conversation...). Everything else goes to the agent.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.syntax import Syntax

from retail_agent.application.agent.graph import AgentReply, AgentSession, ReplyStatus
from retail_agent.interfaces.cli.errors import BUG_MESSAGE
from retail_agent.interfaces.cli.login import describe_access
from retail_agent.shared.tracing import trace_scope

logger = logging.getLogger(__name__)

PROMPT = "[bold cyan]you>[/] "
EXIT_WORDS = frozenset({"/exit", "/quit", "exit", "quit", "bye"})

_STATUS_STYLE = {
    ReplyStatus.ANSWERED: "green",
    ReplyStatus.CLARIFY: "cyan",
    ReplyStatus.DECLINED: "cyan",
    ReplyStatus.BLOCKED: "yellow",
    ReplyStatus.REFUSED: "yellow",
    ReplyStatus.FAILED: "red",
}

EXAMPLES = (
    "What was revenue last month, by category?",
    "Top 10 products by gross margin this year",
    "Which traffic source brings the highest average order value?",
    "How has the return rate changed by month over the last year?",
)


class Agent(Protocol):
    def ask(self, question: str, session: AgentSession) -> AgentReply: ...


Handler = Callable[[str], None]


def _gigabytes(n: int) -> str:
    return f"{n / 1024**3:.2f} GB"


def footer(reply: AgentReply) -> str:
    """One dim line of what the answer cost: LLM calls, queries, data scanned."""
    parts: list[str] = []
    if reply.usage is not None:
        calls = reply.usage.used
        parts.append(f"{calls} LLM call{'s' if calls != 1 else ''}")
    queries = [o for o in reply.outcomes if o.result is not None]
    if queries:
        scanned = sum(o.result.bytes_processed for o in queries if o.result is not None)
        parts.append(f"{len(queries)} quer{'ies' if len(queries) != 1 else 'y'}")
        parts.append(f"{_gigabytes(scanned)} scanned")
    if any(o.result is not None and o.result.truncated for o in reply.outcomes):
        parts.append("result cut at the row limit")
    if reply.trace_id:
        parts.append(f"trace {reply.trace_id}")
    return " · ".join(parts)


@dataclass
class ChatLoop:
    agent: Agent
    session: AgentSession
    console: Console
    read: Callable[[str], str] | None = None
    debug: bool = False
    last_reply: AgentReply | None = None
    last_question: str = ""
    # Checked before a line goes to the agent. Each returns True if it handled the line
    # (e.g. "save that as a report"), so phrases like that never cost an LLM call.
    interceptors: list[Callable[[str], bool]] = field(default_factory=list)
    commands: dict[str, tuple[str, Handler]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.add_command("/help", "show what you can do", self._help)
        self.add_command("/whoami", "who you're signed in as", self._whoami)
        self.add_command("/sql", "show the SQL behind the last answer", self._sql)
        self.add_command("/clear", "forget this conversation and start fresh", self._clear)
        self.add_command("/exit", "leave", lambda _: None)

    def add_command(self, name: str, help_text: str, handler: Handler) -> None:
        self.commands[name] = (help_text, handler)

    # --- Running ---

    def run(self) -> None:
        self._welcome()
        while True:
            try:
                line = self.read_line().strip()
            except (EOFError, KeyboardInterrupt):
                self.console.print()
                break
            if not line:
                continue
            if line.lower() in EXIT_WORDS:
                break
            if line.startswith("/"):
                try:
                    self._command(line)
                except Exception:
                    logger.exception("command %r failed", line)
                    self.console.print(f"[red]{BUG_MESSAGE}[/]")
            elif not self._intercepted(line):
                self.ask(line)
        self.console.print("[dim]Bye![/]")

    def read_line(self, prompt: str = PROMPT) -> str:
        if self.read is not None:
            return self.read(prompt)
        return self.console.input(prompt)

    def _intercepted(self, line: str) -> bool:
        with trace_scope():
            for interceptor in self.interceptors:
                try:
                    if interceptor(line):
                        return True
                except Exception:
                    logger.exception("handling %r failed", line)
                    self.console.print(f"[red]{BUG_MESSAGE}[/]")
                    return True
            return False

    def ask(self, question: str) -> AgentReply:
        # Opened here rather than in the agent so a crash below still logs with the id.
        with trace_scope() as trace_id:
            return self._ask(question, trace_id)

    def _ask(self, question: str, trace_id: str) -> AgentReply:
        try:
            with self.console.status("Looking into it...", spinner="dots"):
                reply = self.agent.ask(question, self.session)
        except KeyboardInterrupt:
            reply = AgentReply(
                "Stopped. Ask something else whenever you're ready.",
                ReplyStatus.FAILED,
                trace_id=trace_id,
            )
        except Exception:
            # A bug, since the agent turns expected failures into replies itself.
            # Log it, apologise, and keep the chat going.
            logger.exception("unexpected error answering %r", question)
            if self.debug:
                self.console.print_exception()
            reply = AgentReply(BUG_MESSAGE, ReplyStatus.FAILED, trace_id=trace_id)
        self.last_reply = reply
        self.last_question = question
        self.show(reply)
        return reply

    def show(self, reply: AgentReply) -> None:
        style = _STATUS_STYLE.get(reply.status, "white")
        self.console.print(Panel(Markdown(reply.text or "(no answer)"), border_style=style))
        line = footer(reply)
        if line:
            self.console.print(f"[dim]{line}[/]")
        if reply.learned:
            self.console.print(
                f"[dim]You've asked for {' and '.join(reply.learned)} a few times now, so "
                "I'll do that by default. (/prefs to change it)[/]"
            )

    # --- Commands ---

    def _command(self, line: str) -> None:
        name, _, argument = line.partition(" ")
        entry = self.commands.get(name.lower())
        if entry is None:
            self.console.print(f"[yellow]I don't know {name}. Type /help to see the commands.[/]")
            return
        entry[1](argument.strip())

    def _welcome(self) -> None:
        user = self.session.user
        examples = "\n".join(f"  • {e}" for e in EXAMPLES)
        self.console.print(
            Panel(
                f"Hi {user.display_name}. Ask me anything about sales, products, orders or "
                f"customers. You can see: {describe_access(user)}.\n\n"
                f"Some ideas:\n{examples}\n\nType /help for commands, /exit to leave.",
                title="Retail Analytics Agent",
                border_style="cyan",
            )
        )

    def _help(self, _: str) -> None:
        width = max(len(name) for name in self.commands)
        for name, (help_text, _handler) in self.commands.items():
            self.console.print(f"  [bold]{name.ljust(width)}[/]  {help_text}")

    def _whoami(self, _: str) -> None:
        user = self.session.user
        self.console.print(
            f"{user.display_name} ({user.role.value}), can see: {describe_access(user)}"
        )

    def _sql(self, _: str) -> None:
        if self.last_reply is None or not self.last_reply.sql:
            self.console.print("[dim]No SQL yet. Ask a question first.[/]")
            return
        for sql in self.last_reply.sql:
            self.console.print(Syntax(sql, "sql", word_wrap=True))

    def _clear(self, _: str) -> None:
        self.session.start_new_conversation()
        self.last_reply = None
        self.console.print("[dim]Done. Starting a fresh conversation.[/]")
