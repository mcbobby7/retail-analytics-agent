"""Recognising "save that as a report" without an LLM call."""

import pytest

from retail_agent.application.reports.intents import SaveIntent, parse_save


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
