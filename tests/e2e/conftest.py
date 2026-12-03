"""Run the real CLI end to end, with only Gemini and BigQuery swapped for fakes.

Everything else is the real thing: argument parsing, login, the composition
root, the agent graph, the safety layers, SQLite, and the chat loop reading
from stdin. The fakes are injected at the two bootstrap functions that build
the outside connections, so these tests also cover the wiring.
"""

import io
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest
from pydantic import SecretStr
from rich.console import Console

from retail_agent import bootstrap
from retail_agent.application.agent.tools import AnalyticsTools
from retail_agent.application.budget import BudgetedLLM
from retail_agent.interfaces.cli import app as cli_app
from retail_agent.shared.settings import Settings
from tests.unit.application.agent.fakes import FakeRunner, Reply, ScriptedLLM, make_tools

ROOT = Path(__file__).parents[2]


@dataclass
class Session:
    output: str
    exit_code: int
    llm: ScriptedLLM
    runner: FakeRunner
    settings: Settings


Chat = Callable[..., Session]


@pytest.fixture
def chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Chat:
    monkeypatch.chdir(tmp_path)
    golden = tmp_path / "golden"
    shutil.copytree(ROOT / "golden" / "trios", golden / "trios")
    settings = Settings(
        _env_file=None,
        gemini_api_key=SecretStr("test"),
        config_dir=ROOT / "config",
        golden_dir=golden,
        database_path=tmp_path / "data" / "agent.db",
    )

    def run(
        lines: list[str],
        replies: list[Reply] | None = None,
        runner: FakeRunner | None = None,
        user: str = "ceo",
    ) -> Session:
        llm = ScriptedLLM(list(replies or []))
        tools, fake_runner = make_tools(runner)

        def fake_llm(_: Settings) -> BudgetedLLM:
            return BudgetedLLM(llm, max_calls=settings.llm_max_calls_per_question)

        def fake_tools(*_: object) -> AnalyticsTools:
            return tools

        monkeypatch.setattr(bootstrap, "build_llm", fake_llm)
        monkeypatch.setattr(bootstrap, "build_tools", fake_tools)
        monkeypatch.setattr("sys.stdin", io.StringIO("".join(f"{line}\n" for line in lines)))
        console = Console(record=True, width=130, force_terminal=False)

        code = cli_app.main(["--user", user], console=console, settings=settings)

        return Session(console.export_text(), code, llm, fake_runner, settings)

    return run
