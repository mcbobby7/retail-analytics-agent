"""Reading style preferences out of plain sentences."""

import pytest

from retail_agent.application.personalization.cues import (
    Cues,
    parse_standing_request,
    read_cues,
    trailing_question,
)
from retail_agent.domain.personalization import AnalysisDepth, AnswerFormat, VisualStyle


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("revenue by month as a table", Cues(answer_format=AnswerFormat.TABLE)),
        ("give me bullet points", Cues(answer_format=AnswerFormat.BULLETS)),
        ("write it as a paragraph", Cues(answer_format=AnswerFormat.PROSE)),
        ("too long", Cues(depth=AnalysisDepth.BRIEF)),
        ("keep it short", Cues(depth=AnalysisDepth.BRIEF)),
        ("I want a deep dive", Cues(depth=AnalysisDepth.DETAILED)),
        ("show it as a chart", Cues(visuals=VisualStyle.CHARTS)),
        ("no charts please", Cues(visuals=VisualStyle.TEXT)),
        ("don't bother with graphs", Cues(visuals=VisualStyle.TEXT)),
        (
            "short answers in a table",
            Cues(answer_format=AnswerFormat.TABLE, depth=AnalysisDepth.BRIEF),
        ),
        ("What was revenue last month?", Cues()),
    ],
)
def test_reading_cues(text: str, expected: Cues) -> None:
    assert read_cues(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "From now on, use tables",
        "I prefer bullet points",
        "Always keep it brief",
        "Never show me charts",
        "By default go into more detail",
    ],
)
def test_standing_requests_are_recognised(text: str) -> None:
    request = parse_standing_request(text)

    assert request is not None and not request.cues.empty


@pytest.mark.parametrize(
    "text",
    [
        "Revenue by month as a table",  # a one-off, not a standing request
        "Always the same question: what's revenue?",  # a question
        "Never mind, what about margin?",
        "From now on, be nice",  # no style we know about
    ],
)
def test_ordinary_sentences_are_left_alone(text: str) -> None:
    assert parse_standing_request(text) is None


def test_remember_makes_a_note() -> None:
    request = parse_standing_request("Remember that I care about margin, not revenue.")

    assert request is not None
    assert request.note == "I care about margin, not revenue"
    assert request.cues.empty


def test_a_question_tacked_onto_a_request_is_found() -> None:
    assert trailing_question("From now on use tables, and show revenue by month") == (
        "show revenue by month"
    )
    assert trailing_question("Always show revenue in tables") == ""
    assert trailing_question("From now on use tables.") == ""


def test_cues_describe_themselves() -> None:
    cues = Cues(AnswerFormat.TABLE, AnalysisDepth.BRIEF, VisualStyle.TEXT)

    assert cues.describe() == ["table format", "brief answers", "no charts"]
