"""Simulated sign-in: --user, the environment, or a menu."""

from pathlib import Path

import pytest
from rich.console import Console

from retail_agent.infrastructure.access.directory_loader import load_user_directory
from retail_agent.interfaces.cli.app import main
from retail_agent.interfaces.cli.login import USER_ENV, choose_user
from retail_agent.shared.errors import NotFoundError
from retail_agent.shared.settings import Settings

CONFIG = Path(__file__).parents[4] / "config"
DIRECTORY = load_user_directory(CONFIG / "access.yaml")


def console() -> Console:
    return Console(record=True, width=120, force_terminal=False)


def test_user_flag_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(USER_ENV, "ceo")

    assert choose_user(DIRECTORY, console(), requested="denim").id == "denim"


def test_environment_variable_is_used_next(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(USER_ENV, "premium")

    assert choose_user(DIRECTORY, console(), requested=None).id == "premium"


def test_unknown_user_flag_is_an_error_listing_the_options() -> None:
    with pytest.raises(NotFoundError):
        choose_user(DIRECTORY, console(), requested="mallory")


def test_without_a_choice_you_get_a_menu_and_can_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(USER_ENV, raising=False)
    answers = iter(["mallory", "outdoor"])
    out = console()

    user = choose_user(DIRECTORY, out, requested=None, ask=lambda _: next(answers))

    assert user.id == "outdoor"
    text = out.export_text()
    assert "Chris Okafor" in text
    assert "There's no user called 'mallory'" in text


def test_list_users_prints_everyone_and_their_brands() -> None:
    out = console()

    code = main(["--list-users"], console=out, settings=Settings(_env_file=None, config_dir=CONFIG))

    assert code == 0
    text = out.export_text()
    assert "Jordan Ellis" in text
    assert "all brands" in text
    assert "Levi's" in text
