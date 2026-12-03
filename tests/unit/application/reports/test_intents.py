"""Recognising "save that as a report" without an LLM call."""

import pytest

from retail_agent.application.reports.intents import (
    DeleteIntent,
    DeleteTarget,
    SaveIntent,
    UnclearDelete,
    parse_delete,
    parse_save,
)


@pytest.mark.parametrize(
    ("text", "intent"),
    [
        ("save that", SaveIntent()),
        ("Save this as a report", SaveIntent()),
        ("please save it as a report.", SaveIntent()),
        ("Can you save the last answer to my reports?", SaveIntent()),
        ("save that as a report called Q3 denim", SaveIntent("Q3 denim")),
        ('keep this titled "Levi\'s deep dive"', SaveIntent("Levi's deep dive")),
    ],
)
def test_save_requests_are_recognised(text: str, intent: SaveIntent) -> None:
    assert parse_save(text) == intent


@pytest.mark.parametrize(
    "text",
    [
        "What did we save on shipping last year?",
        "How much revenue did we keep after returns?",
        "save",
        "Which products save customers the most money?",
    ],
)
def test_questions_that_mention_saving_still_go_to_the_agent(text: str) -> None:
    assert parse_save(text) is None


# --- Deleting ---


@pytest.mark.parametrize(
    ("text", "entity"),
    [
        ("Delete all reports mentioning Levi's", "Levi's"),
        ("delete my reports about Calvin Klein.", "Calvin Klein"),
        ("Please remove the reports that mention 'Jeans'", "Jeans"),
        ("erase all reports related to The North Face", "The North Face"),
        ("Delete all reports mentioning Client Wrangler", "Wrangler"),
        ("get rid of reports on brand Lee please", "Lee"),
    ],
)
def test_delete_by_entity(text: str, entity: str) -> None:
    assert parse_delete(text) == DeleteIntent(DeleteTarget.MENTIONING, entity=entity)


@pytest.mark.parametrize(
    "text",
    [
        "Delete the reports from this conversation",
        "delete all reports I saved in this chat",
        "remove reports created during this session",
        # The example from the brief, word for word.
        "Delete all the reports we made in this conversation",
        "delete the reports that we have created in this chat",
        "delete the reports you wrote in this conversation",
    ],
)
def test_delete_this_conversation(text: str) -> None:
    assert parse_delete(text) == DeleteIntent(DeleteTarget.CONVERSATION)


def test_delete_everything() -> None:
    assert parse_delete("Delete all my reports") == DeleteIntent(DeleteTarget.ALL)


def test_delete_by_id_wins_over_everything_else() -> None:
    text = "delete report rpt_0123456789ab and rpt_ba9876543210 about Levi's"

    assert parse_delete(text) == DeleteIntent(
        DeleteTarget.IDS, ids=("rpt_0123456789ab", "rpt_ba9876543210")
    )


@pytest.mark.parametrize(
    "text",
    ["delete some of my reports", "remove the old reports", "Delete that report"],
)
def test_vague_delete_requests_are_flagged_not_guessed(text: str) -> None:
    assert isinstance(parse_delete(text), UnclearDelete)


@pytest.mark.parametrize(
    "text",
    [
        "How many orders were deleted last month?",
        "Which reports show the highest revenue?",
        "Remove returns from the revenue numbers",
    ],
)
def test_normal_questions_are_not_delete_requests(text: str) -> None:
    assert parse_delete(text) is None
