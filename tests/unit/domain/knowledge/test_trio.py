from dataclasses import replace
from datetime import UTC, datetime

import pytest

from retail_agent.domain.knowledge import Trio, TrioSource, TrioStatus

NOW = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)

SQL = """
SELECT p.category, SUM(oi.sale_price) AS revenue
FROM order_items oi JOIN products p ON oi.product_id = p.id
GROUP BY p.category
"""


def analyst_trio(**overrides: object) -> Trio:
    trio = Trio.from_analyst(
        question="Which categories bring in the most revenue?",
        sql=SQL,
        report="Jeans and outerwear drive about 30% of revenue...",
        author="analyst@company",
        created_at=NOW,
        tags=["Revenue", " category ", ""],
    )
    return replace(trio, **overrides)  # type: ignore[arg-type]


def agent_trio() -> Trio:
    return Trio.from_agent(
        question="How did Levi's do last quarter?",
        sql="WITH q AS (SELECT 1) SELECT * FROM q",
        report="Levi's revenue rose 8%...",
        created_at=NOW,
    )


# --- Creation ---


def test_analyst_trios_are_approved_and_usable_straight_away() -> None:
    trio = analyst_trio()

    assert trio.source is TrioSource.ANALYST
    assert trio.status is TrioStatus.APPROVED
    assert trio.is_usable
    assert trio.id.startswith("trio_")
    assert trio.sql.startswith("SELECT")


def test_agent_trios_start_as_drafts_and_are_not_used() -> None:
    trio = agent_trio()

    assert trio.source is TrioSource.AGENT
    assert trio.status is TrioStatus.DRAFT
    assert not trio.is_usable


def test_tags_are_cleaned_up() -> None:
    assert analyst_trio().tags == {"revenue", "category"}


def test_search_text_combines_question_and_tags() -> None:
    assert analyst_trio().search_text == (
        "Which categories bring in the most revenue? category revenue"
    )


# --- Lifecycle ---


def test_reviewer_can_approve_a_draft() -> None:
    approved = agent_trio().approve("analyst@company")

    assert approved.status is TrioStatus.APPROVED
    assert approved.reviewed_by == "analyst@company"
    assert approved.is_usable


def test_only_drafts_can_be_approved() -> None:
    with pytest.raises(ValueError, match="Only draft"):
        analyst_trio().approve("someone")


def test_agent_trio_cannot_be_approved_without_a_reviewer() -> None:
    with pytest.raises(ValueError, match="named reviewer"):
        agent_trio().approve("  ")


def test_retired_trios_are_no_longer_used() -> None:
    retired = analyst_trio().retire("Revenue definition now excludes returns")

    assert retired.status is TrioStatus.RETIRED
    assert not retired.is_usable
    assert retired.retired_reason == "Revenue definition now excludes returns"


def test_retiring_needs_a_reason() -> None:
    with pytest.raises(ValueError, match="why"):
        analyst_trio().retire("")


def test_cannot_retire_twice() -> None:
    with pytest.raises(ValueError, match="already retired"):
        analyst_trio().retire("old").retire("older")


# --- Invariants ---


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM orders",
        "DROP TABLE users",
        "UPDATE users SET email = ''",
        "selectx * from users",
    ],
)
def test_sql_must_be_read_only(sql: str) -> None:
    with pytest.raises(ValueError, match="read-only"):
        analyst_trio(sql=sql)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"question": " "}, "needs a question"),
        ({"report": ""}, "needs a report"),
        ({"question": "x" * 1001}, "limited to 1000"),
        ({"created_at": datetime(2026, 12, 2)}, "timezone"),
    ],
)
def test_invalid_trios_are_rejected(overrides: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        analyst_trio(**overrides)
