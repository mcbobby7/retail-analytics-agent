"""Entry point for ``retail-agent`` (or ``python -m retail_agent``)."""

import argparse
import sys
from collections.abc import Sequence

from rich.console import Console

from retail_agent import __version__
from retail_agent.application.agent.graph import AgentSession
from retail_agent.bootstrap import build_app
from retail_agent.infrastructure.access.directory_loader import load_user_directory
from retail_agent.interfaces.cli.chat import ChatLoop
from retail_agent.interfaces.cli.errors import setup_logging, show_startup_error
from retail_agent.interfaces.cli.login import USER_ENV, choose_user, users_table
from retail_agent.interfaces.cli.observability import ObservabilityCommands
from retail_agent.interfaces.cli.preferences import PreferenceCommands
from retail_agent.interfaces.cli.reports import ReportCommands
from retail_agent.shared.settings import Settings, get_settings

ACCESS_FILE = "access.yaml"


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="retail-agent",
        description="Ask questions about the store's sales, products, orders and customers.",
    )
    parser.add_argument("--user", help=f"who you are, from config/access.yaml (or set {USER_ENV})")
    parser.add_argument(
        "--list-users", action="store_true", help="show who you can sign in as, then exit"
    )
    parser.add_argument(
        "--debug", action="store_true", help="log everything and show full error details"
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser.parse_args(argv)


def main(
    argv: Sequence[str] | None = None,
    *,
    console: Console | None = None,
    settings: Settings | None = None,
) -> int:
    args = parse_args(argv)
    console = console or Console()
    try:
        settings = settings or get_settings()
        setup_logging(settings.log_level, debug=args.debug)
        directory = load_user_directory(settings.config_dir / ACCESS_FILE)

        if args.list_users:
            console.print(users_table(directory))
            return 0

        user = choose_user(directory, console, requested=args.user)
        with console.status("Starting up...", spinner="dots"):
            app = build_app(settings)
    except (EOFError, KeyboardInterrupt):
        console.print("\n[dim]Bye![/]")
        return 130
    except Exception as error:
        return show_startup_error(console, error, debug=args.debug)

    loop = ChatLoop(app.agent, AgentSession(user), console, debug=args.debug)
    ReportCommands(loop, app.save_report, app.reports, app.delete_reports).install()
    ObservabilityCommands(loop, app.traces).install()
    PreferenceCommands(loop, app.preferences, app.drafts, app.persona).install()
    loop.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
