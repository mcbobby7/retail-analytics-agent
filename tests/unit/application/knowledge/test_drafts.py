"""Answers marked /good become draft trios, never approved ones."""

from datetime import datetime
from pathlib import Path

from retail_agent.application.agent.graph import AgentReply, ReplyStatus
from retail_agent.application.agent.tools import ToolOutcome, ToolStatus
from retail_agent.application.knowledge.drafts import DraftTrios
from retail_agent.domain.knowledge import Trio, TrioStatus
from retail_agent.infrastructure.knowledge.trio_files import FolderDraftStore, load_trios

NOW = datetime(2026, 12, 2, 9, 0).astimezone()


def reply(*sql: str, status: ReplyStatus = ReplyStatus.ANSWERED) -> AgentReply:
    outcomes = tuple(ToolOutcome("query_metrics", ToolStatus.OK, sql=s) for s in sql)
    return AgentReply("Jeans led with $10k.", status, outcomes=outcomes, trace_id="trc_1")


class Memory:
    def __init__(self) -> None:
        self.saved: list[Trio] = []

    def add(self, trio: Trio) -> None:
        self.saved.append(trio)


def test_a_good_answer_becomes_a_draft() -> None:
    store = Memory()

    trio = DraftTrios(store, now=lambda: NOW).from_reply("Revenue by category?", reply("SELECT 1"))

    assert trio is not None and store.saved == [trio]
    assert trio.status is TrioStatus.DRAFT
    assert not trio.is_usable
    assert trio.author == "agent"
    assert trio.report == "Jeans led with $10k."


def test_several_steps_are_kept_in_order() -> None:
    store = Memory()

    DraftTrios(store).from_reply("q", reply("SELECT 1", "WITH a AS (SELECT 2) SELECT * FROM a;"))

    assert store.saved[0].sql == "SELECT 1\n\n-- next step\nWITH a AS (SELECT 2) SELECT * FROM a"


def test_answers_without_a_query_or_that_failed_are_skipped() -> None:
    store = Memory()
    drafts = DraftTrios(store)

    assert drafts.from_reply("hi", reply()) is None
    assert drafts.from_reply("q", reply("SELECT 1", status=ReplyStatus.FAILED)) is None
    assert store.saved == []


def test_a_failing_store_is_not_an_error() -> None:
    class Full:
        def add(self, trio: Trio) -> None:
            raise OSError("disk full")

    assert DraftTrios(Full()).from_reply("q", reply("SELECT 1")) is None


def test_drafts_are_written_as_yaml_and_read_back(tmp_path: Path) -> None:
    folder = tmp_path / "drafts"

    trio = DraftTrios(FolderDraftStore(folder), now=lambda: NOW).from_reply(
        "Revenue by category?", reply("SELECT category, SUM(x) FROM t GROUP BY 1")
    )

    (loaded,) = load_trios(folder)
    assert trio is not None and loaded.id == trio.id
    assert loaded.status is TrioStatus.DRAFT
