import pytest

from retail_agent.domain.access import UserId
from retail_agent.domain.personalization import (
    AnalysisDepth,
    AnswerFormat,
    UserPreferences,
    VisualStyle,
)

USER_A = UserId("user_a")
USER_B = UserId("user_b")


def test_defaults_give_no_extra_instructions() -> None:
    prefs = UserPreferences.defaults_for(USER_A)

    assert prefs.answer_format is AnswerFormat.AUTO
    assert prefs.depth is AnalysisDepth.STANDARD
    assert prefs.visuals is VisualStyle.AUTO
    assert prefs.as_instructions() == ""


def test_two_users_can_prefer_different_formats() -> None:
    # The brief's example: User A likes tables, User B likes bullet points.
    a = UserPreferences.defaults_for(USER_A).with_format(AnswerFormat.TABLE)
    b = UserPreferences.defaults_for(USER_B).with_format(AnswerFormat.BULLETS)

    assert "tables" in a.as_instructions()
    assert "bullet points" in b.as_instructions()


def test_depth_and_visuals_show_up_in_instructions() -> None:
    prefs = (
        UserPreferences.defaults_for(USER_A)
        .with_depth(AnalysisDepth.DETAILED)
        .with_visuals(VisualStyle.CHARTS)
    )

    text = prefs.as_instructions()
    assert "Go deep" in text
    assert "chart" in text


def test_updates_return_a_new_object() -> None:
    original = UserPreferences.defaults_for(USER_A)

    updated = original.with_format(AnswerFormat.TABLE)

    assert original.answer_format is AnswerFormat.AUTO
    assert updated.answer_format is AnswerFormat.TABLE


def test_notes_are_added_to_instructions() -> None:
    prefs = UserPreferences.defaults_for(USER_A).remember("Always compare against last year")

    assert prefs.as_instructions() == "- Always compare against last year"


def test_repeated_note_moves_to_the_end_instead_of_duplicating() -> None:
    prefs = (
        UserPreferences.defaults_for(USER_A)
        .remember("Use USD")
        .remember("Compare to last year")
        .remember("use   usd")
    )

    assert prefs.notes == ("Compare to last year", "use usd")


def test_oldest_notes_drop_off_past_the_limit() -> None:
    prefs = UserPreferences.defaults_for(USER_A)
    for i in range(12):
        prefs = prefs.remember(f"note {i}")

    assert len(prefs.notes) == 10
    assert prefs.notes[0] == "note 2"
    assert prefs.notes[-1] == "note 11"


def test_forget_removes_a_note() -> None:
    prefs = UserPreferences.defaults_for(USER_A).remember("Use USD").remember("Be brief")

    assert prefs.forget("use usd").notes == ("Be brief",)


@pytest.mark.parametrize(("note", "message"), [("   ", "blank"), ("x" * 201, "limited to 200")])
def test_bad_notes_are_rejected(note: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        UserPreferences.defaults_for(USER_A).remember(note)


def test_too_many_notes_are_rejected_on_creation() -> None:
    with pytest.raises(ValueError, match="at most 10"):
        UserPreferences(USER_A, notes=tuple(str(i) for i in range(11)))
