"""What the model is told about dates."""

from datetime import date

import pytest

from retail_agent.application.agent import prompts
from tests.unit.application.agent.fakes import SAM

DECEMBER = date(2026, 12, 4)


def test_last_quarter_is_the_last_finished_one() -> None:
    text = prompts.calendar(DECEMBER)

    assert "- last quarter: 2026-07-01 to 2026-09-30" in text
    assert "- the quarter before that: 2026-04-01 to 2026-06-30" in text
    assert "- this quarter, not finished yet: 2026-10-01 to 2026-12-04" in text


def test_the_calendar_crosses_into_the_previous_year() -> None:
    text = prompts.calendar(date(2027, 1, 1))

    assert "- last month: 2026-12-01 to 2026-12-31" in text
    assert "- last quarter: 2026-10-01 to 2026-12-31" in text
    assert "- the quarter before that: 2026-07-01 to 2026-09-30" in text
    assert "- last year: 2026-01-01 to 2026-12-31" in text
    assert "- the year before that: 2025-01-01 to 2025-12-31" in text


@pytest.mark.parametrize(
    "prompt",
    [
        prompts.planner_prompt(menu="", user=SAM, today=DECEMBER, max_steps=3),
        prompts.repair_prompt(menu="", user=SAM, today=DECEMBER),
        prompts.answer_prompt(today=DECEMBER),
    ],
    ids=["plan", "repair", "answer"],
)
def test_every_step_gets_the_calendar(prompt: str) -> None:
    assert prompts.calendar(DECEMBER) in prompt
