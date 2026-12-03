"""Turning failures into messages a person can act on.

Nobody using this should ever see a Python traceback. Setup problems (no key,
no Google login, a broken config file) get a short explanation of what to fix.
Bugs get a polite apology on screen and the full details in the log file, and
the chat keeps going. Run with --debug to see tracebacks while developing.
"""

import logging
from pathlib import Path

from pydantic import ValidationError
from rich.console import Console
from rich.panel import Panel

from retail_agent.infrastructure.observability.json_logging import JsonFormatter, TraceIdFilter
from retail_agent.shared.errors import AgentError, ConfigurationError

logger = logging.getLogger("retail_agent")

LOG_FILE = Path("logs") / "agent.jsonl"
BUG_MESSAGE = (
    "Something went wrong on my side and I couldn't finish that. It's been logged. "
    "You can try again, or ask it a different way."
)
# Chatty libraries whose INFO logs would only add noise.
_QUIET = ("httpx", "httpcore", "google", "urllib3", "langgraph")


def setup_logging(level: str, *, log_file: Path = LOG_FILE, debug: bool = False) -> None:
    """Logs go to a file as JSON lines, so they never get mixed into the chat.

    Find everything about one question with ``grep trc_... logs/agent.jsonl``.
    """
    log_file.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(log_file, encoding="utf-8")
    handler.setFormatter(JsonFormatter())
    handler.addFilter(TraceIdFilter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel("DEBUG" if debug else level)
    for name in _QUIET:
        logging.getLogger(name).setLevel(logging.WARNING)


def show_startup_error(console: Console, error: Exception, *, debug: bool = False) -> int:
    """Explain why the agent can't start. Returns the exit code."""
    if isinstance(error, ConfigurationError):
        title, message = "Setup needed", error.user_message
        details = error.detail
    elif isinstance(error, AgentError):
        title, message, details = "Can't start", error.user_message, error.detail
    elif isinstance(error, ValidationError):
        # Settings from .env or the environment that don't make sense.
        title = "Setup needed"
        message = "Some settings in .env aren't valid. Check the values below against .env.example."
        details = str(error)
    else:
        logger.exception("startup failed")
        title, message, details = "Can't start", BUG_MESSAGE, f"{type(error).__name__}: {error}"

    body = message if not details or details == message else f"{message}\n\n[dim]{details}[/]"
    console.print(Panel(body, title=title, border_style="red"))
    if debug:
        console.print_exception()
    return 2
