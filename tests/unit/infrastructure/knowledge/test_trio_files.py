"""Trio YAML files: the seed set, and what happens with bad files."""

import re
from pathlib import Path

import pytest
import yaml

from retail_agent.domain.knowledge import TrioSource, TrioStatus
from retail_agent.infrastructure.knowledge.trio_files import dump_trio, load_trios, parse_trio
from retail_agent.infrastructure.privacy.policy_loader import load_privacy_policy
from retail_agent.shared.errors import ConfigurationError

ROOT = Path(__file__).parents[4]
SEED = ROOT / "golden" / "trios"

GOOD = {
    "id": "trio_example",
    "question": "Revenue by month?",
    "tags": ["Revenue", " monthly "],
    "author": "analytics-team",
    "created_at": "2026-03-02",
    "status": "approved",
    "interpretation": "Exclude returns.",
    "sql": "SELECT 1\n",
    "report": "It went up.\n",
}


# --- The seed set ---


def test_the_seed_trios_all_load_and_are_approved() -> None:
    trios = load_trios(SEED)

    assert len(trios) >= 8
    assert all(t.status is TrioStatus.APPROVED for t in trios)
    assert all(t.source is TrioSource.ANALYST for t in trios)
    assert all(t.interpretation for t in trios)


def test_the_seed_trios_cover_the_questions_in_the_brief() -> None:
    questions = " ".join(t.question.lower() for t in load_trios(SEED))

    for topic in ("churn", "texas", "report", "compare", "top 10 customers", "monthly"):
        assert topic in questions


def test_no_seed_trio_selects_personal_data() -> None:
    policy = load_privacy_policy(ROOT / "config" / "privacy.yaml")
    pii_columns = {ref.column for ref in policy.pii}

    for trio in load_trios(SEED):
        words = set(re.findall(r"\b\w+\b", trio.sql.lower()))
        assert not words & pii_columns, f"{trio.id} mentions {words & pii_columns}"


# --- Parsing ---


def test_a_good_file_becomes_a_trio() -> None:
    trio = parse_trio(GOOD)

    assert trio.id == "trio_example"
    assert trio.tags == frozenset({"revenue", "monthly"})
    assert trio.sql == "SELECT 1"
    assert trio.created_at.tzinfo is not None
    assert trio.interpretation == "Exclude returns."


def test_agent_drafts_are_marked_as_coming_from_the_agent() -> None:
    trio = parse_trio({**GOOD, "author": "agent", "status": "draft"})

    assert trio.source is TrioSource.AGENT
    assert not trio.is_usable


@pytest.mark.parametrize(
    ("change", "complaint"),
    [
        ({"status": "maybe"}, "wrong structure"),
        ({"id": "Revenue Trio"}, "wrong structure"),
        ({"sql": "DELETE FROM orders"}, "read-only"),
        ({"surprise": 1}, "wrong structure"),
        ({"status": "retired"}, "retired"),
        ({"author": "agent", "status": "approved"}, "reviewer"),
    ],
)
def test_bad_files_fail_with_a_reason(change: dict[str, object], complaint: str) -> None:
    with pytest.raises(ConfigurationError, match=complaint):
        parse_trio({**GOOD, **change}, source="bad.yaml")


def test_a_missing_folder_means_no_trios(tmp_path: Path) -> None:
    assert load_trios(tmp_path / "nope") == []


def test_duplicate_ids_are_refused(tmp_path: Path) -> None:
    for name in ("a.yaml", "b.yaml"):
        (tmp_path / name).write_text(yaml.safe_dump(GOOD))

    with pytest.raises(ConfigurationError, match="unique"):
        load_trios(tmp_path)


def test_broken_yaml_names_the_file(tmp_path: Path) -> None:
    (tmp_path / "broken.yaml").write_text("id: [unclosed")

    with pytest.raises(ConfigurationError, match=r"broken\.yaml"):
        load_trios(tmp_path)


# --- Writing ---


def test_a_dumped_trio_reads_back_the_same(tmp_path: Path) -> None:
    original = parse_trio({**GOOD, "sql": "SELECT a,\n  b\nFROM t"})

    (tmp_path / "x.yaml").write_text(dump_trio(original))
    (loaded,) = load_trios(tmp_path)

    assert loaded == original
    assert "sql: |" in dump_trio(original)
