"""Simulated sign-in for the CLI.

There's no real authentication in the prototype. You pick who you are with
``--user`` (or RETAIL_AGENT_USER), from the people in config/access.yaml, and
the agent applies that person's brand scope from then on. If you don't pick,
you get a short menu. In production this would be the SSO identity instead.
"""

import os
from collections.abc import Callable

from rich.console import Console
from rich.table import Table

from retail_agent.domain.access import User, UserDirectory

USER_ENV = "RETAIL_AGENT_USER"


def describe_access(user: User) -> str:
    if user.scope.unrestricted:
        return "all brands"
    return ", ".join(user.scope.sorted_brands())


def users_table(directory: UserDirectory) -> Table:
    table = Table(title="People you can sign in as", title_justify="left")
    table.add_column("--user")
    table.add_column("Name")
    table.add_column("Role")
    table.add_column("Can see")
    for user in directory:
        table.add_row(user.id, user.display_name, user.role.value, describe_access(user))
    return table


def choose_user(
    directory: UserDirectory,
    console: Console,
    *,
    requested: str | None,
    ask: Callable[[str], str] = input,
) -> User:
    """Who is using the agent: from --user, then the environment, then a menu."""
    wanted = requested or os.environ.get(USER_ENV)
    if wanted:
        return directory.get(wanted)

    console.print(users_table(directory))
    while True:
        answer = ask("Who are you? (type the --user value) ").strip()
        try:
            return directory.get(answer)
        except Exception as error:  # NotFoundError, but keep asking whatever it was
            console.print(f"[yellow]{getattr(error, 'user_message', error)}[/]")
