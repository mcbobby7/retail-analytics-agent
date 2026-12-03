"""Preferences: saying so, feedback, and habits."""

from datetime import datetime

import pytest

from retail_agent.application.personalization.cues import parse_standing_request
from retail_agent.application.personalization.service import (
    HABIT_THRESHOLD,
    Preferences,
    Rating,
)
from retail_agent.domain.access import UserId
from retail_agent.domain.personalization import AnalysisDepth, AnswerFormat, VisualStyle
from retail_agent.infrastructure.persistence.preference_store import SqlitePreferenceStore
from retail_agent.infrastructure.persistence.sqlite import open_database

SAM = UserId("denim")
PRIYA = UserId("premium")
NOW = datetime(2026, 12, 2, 9, 0).astimezone()


@pytest.fixture
def store() -> SqlitePreferenceStore:
    return SqlitePreferenceStore(open_database(":memory:"))


@pytest.fixture
def prefs(store: SqlitePreferenceStore) -> Preferences:
    return Preferences(store, now=lambda: NOW)


def test_new_people_get_the_defaults(prefs: Preferences) -> None:
    current = prefs.for_user(SAM)

    assert current.answer_format is AnswerFormat.AUTO
    assert current.as_instructions() == ""


def test_saying_so_changes_it_for_that_person_only(prefs: Preferences) -> None:
    request = parse_standing_request("From now on use tables")
    assert request is not None

    prefs.apply(SAM, request)

    assert prefs.for_user(SAM).answer_format is AnswerFormat.TABLE
    assert prefs.for_user(PRIYA).answer_format is AnswerFormat.AUTO


def test_user_a_tables_user_b_bullets(prefs: Preferences) -> None:
    for user, text in ((SAM, "I prefer tables"), (PRIYA, "I prefer bullet points")):
        request = parse_standing_request(text)
        assert request is not None
        prefs.apply(user, request)

    assert "tables" in prefs.for_user(SAM).as_instructions()
    assert "bullet points" in prefs.for_user(PRIYA).as_instructions()


def test_notes_are_kept(prefs: Preferences) -> None:
    request = parse_standing_request("Remember that I care about margin")
    assert request is not None

    prefs.apply(SAM, request)

    assert prefs.for_user(SAM).notes == ("I care about margin",)


def test_feedback_with_a_reason_changes_the_style(prefs: Preferences) -> None:
    prefs.feedback(SAM, "trc_1", Rating.BAD, "too long")

    assert prefs.for_user(SAM).depth is AnalysisDepth.BRIEF


def test_feedback_without_a_reason_is_stored_but_changes_nothing(
    prefs: Preferences, store: SqlitePreferenceStore
) -> None:
    prefs.feedback(SAM, "trc_1", Rating.GOOD)

    rows = store._db.execute("SELECT * FROM feedback").fetchall()
    assert [(r["trace_id"], r["rating"]) for r in rows] == [("trc_1", "good")]
    assert prefs.for_user(SAM) == prefs.for_user(PRIYA).__class__.defaults_for(SAM)


def test_one_question_isnt_a_habit_but_several_are(prefs: Preferences) -> None:
    learned: list[list[str]] = []
    for _ in range(HABIT_THRESHOLD):
        assert prefs.for_user(SAM).visuals is VisualStyle.AUTO
        learned.append(prefs.observe(SAM, "revenue by month as a chart"))

    assert learned[:-1] == [[]] * (HABIT_THRESHOLD - 1)
    assert learned[-1] == ["charts"]
    assert prefs.for_user(SAM).visuals is VisualStyle.CHARTS


def test_mixed_signals_dont_add_up(prefs: Preferences) -> None:
    prefs.observe(SAM, "as a table")
    prefs.observe(SAM, "as bullet points")
    prefs.observe(SAM, "as a table")

    assert prefs.for_user(SAM).answer_format is AnswerFormat.AUTO


def test_hints_that_match_the_current_default_dont_count(
    prefs: Preferences, store: SqlitePreferenceStore
) -> None:
    request = parse_standing_request("Always use tables")
    assert request is not None
    prefs.apply(SAM, request)

    prefs.observe(SAM, "as a table")

    assert store.habits(SAM) == {}


def test_reset_clears_preferences_and_habits(
    prefs: Preferences, store: SqlitePreferenceStore
) -> None:
    prefs.feedback(SAM, None, Rating.BAD, "too long")
    prefs.observe(SAM, "as a table")

    prefs.reset(SAM)

    assert prefs.for_user(SAM).depth is AnalysisDepth.STANDARD
    assert store.habits(SAM) == {}


def test_preferences_survive_a_restart(tmp_path: object) -> None:
    from pathlib import Path

    path = Path(str(tmp_path)) / "agent.db"
    request = parse_standing_request("I prefer bullet points")
    assert request is not None
    Preferences(SqlitePreferenceStore(open_database(path))).apply(SAM, request)

    again = Preferences(SqlitePreferenceStore(open_database(path)))

    assert again.for_user(SAM).answer_format is AnswerFormat.BULLETS
