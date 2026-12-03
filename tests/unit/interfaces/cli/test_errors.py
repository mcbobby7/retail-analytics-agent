"""Nobody sees a traceback: setup problems and bugs get clear messages."""

from pathlib import Path

import pytest
from pydantic import SecretStr
from rich.console import Console

from retail_agent.application.agent.graph import AgentReply, AgentSession, ReplyStatus
from retail_agent.domain.access import User
from retail_agent.interfaces.cli import app as cli_app
from retail_agent.interfaces.cli.chat import ChatLoop
from retail_agent.interfaces.cli.errors import BUG_MESSAGE, setup_logging
from retail_agent.shared.errors import ConfigurationError
from retail_agent.shared.settings import Settings

CONFIG = Path(__file__).parents[4] / "config"


@pytest.fixture(autouse=True)
def logs_in_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)


def console() -> Console:
    return Console(record=True, width=120, force_terminal=False)


def settings(**overrides: object) -> Settings:
    values: dict[str, object] = {"config_dir": CONFIG, "gemini_api_key": SecretStr("k")}
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


def test_missing_setup_explains_what_to_do(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_: Settings) -> None:
        raise ConfigurationError(
            "no ADC", user_message="Run `gcloud auth application-default login`."
        )

    monkeypatch.setattr(cli_app, "build_app", broken)
    out = console()

    code = cli_app.main(["--user", "ceo"], console=out, settings=settings())

    text = out.export_text()
    assert code == 2
    assert "Setup needed" in text
    assert "gcloud auth application-default login" in text
    assert "Traceback" not in text


def test_an_unknown_user_is_explained_not_crashed() -> None:
    out = console()

    code = cli_app.main(["--user", "mallory"], console=out, settings=settings())

    assert code == 2
    assert "There's no user called 'mallory'" in out.export_text()


def test_a_broken_config_folder_is_explained(tmp_path: Path) -> None:
    out = console()

    code = cli_app.main(["--list-users"], console=out, settings=settings(config_dir=tmp_path))

    assert code == 2
    assert "access file not found" in out.export_text()


def test_a_startup_bug_is_logged_and_apologised_for(monkeypatch: pytest.MonkeyPatch) -> None:
    def bug(_: Settings) -> None:
        raise KeyError("oops")

    monkeypatch.setattr(cli_app, "build_app", bug)
    out = console()

    code = cli_app.main(["--user", "ceo"], console=out, settings=settings())

    assert code == 2
    assert "went wrong on my side" in out.export_text()
    assert "KeyError" in Path("logs/agent.jsonl").read_text()


class ExplodingAgent:
    def __init__(self) -> None:
        self.calls = 0

    def ask(self, question: str, session: AgentSession) -> AgentReply:
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("bug in the agent")
        return AgentReply("Fine now.", ReplyStatus.ANSWERED)


def test_a_bug_while_answering_doesnt_end_the_chat() -> None:
    setup_logging("INFO")
    lines = iter(["first", "second"])
    out = console()

    def read(_: str) -> str:
        try:
            return next(lines)
        except StopIteration:
            raise EOFError from None

    agent = ExplodingAgent()
    ChatLoop(agent, AgentSession(User.ceo("ceo", "Jordan")), out, read=read).run()

    text = out.export_text()
    assert BUG_MESSAGE.split(".")[0] in text
    assert "Fine now." in text
    assert agent.calls == 2
    assert "bug in the agent" in Path("logs/agent.jsonl").read_text()


def test_log_lines_are_json_and_tagged_with_the_trace_id() -> None:
    import json

    setup_logging("INFO")
    lines = iter(["first"])
    out = console()

    def read(_: str) -> str:
        try:
            return next(lines)
        except StopIteration:
            raise EOFError from None

    ChatLoop(ExplodingAgent(), AgentSession(User.ceo("ceo", "Jordan")), out, read=read).run()

    entries = [json.loads(x) for x in Path("logs/agent.jsonl").read_text().splitlines()]
    crash = next(e for e in entries if "bug in the agent" in e.get("error", ""))
    assert crash["trace_id"].startswith("trc_")
    assert crash["trace_id"] in out.export_text()
