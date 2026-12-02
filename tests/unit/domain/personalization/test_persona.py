from datetime import UTC, datetime

import pytest

from retail_agent.domain.personalization import Persona


def test_default_persona_is_usable_out_of_the_box() -> None:
    text = Persona.default().as_instructions()

    assert text.startswith("Tone: clear, concise and business-focused.")
    assert "next steps" in text


def test_weekly_tone_change() -> None:
    persona = Persona(
        name="Week 49",
        tone="upbeat and energetic",
        instructions="Celebrate wins first, then flag risks.",
        version=7,
        updated_by="ceo-office",
        updated_at=datetime(2026, 12, 1, 9, 0, tzinfo=UTC),
    )

    assert persona.as_instructions() == (
        "Tone: upbeat and energetic.\nCelebrate wins first, then flag risks."
    )
    assert persona.version == 7


def test_instructions_are_optional() -> None:
    assert Persona(name="Plain", tone="neutral").as_instructions() == "Tone: neutral."


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"name": " ", "tone": "neutral"}, "needs a name"),
        ({"name": "P", "tone": "  "}, "needs a tone"),
        ({"name": "P", "tone": "neutral", "instructions": "x" * 4001}, "limited to 4000"),
        ({"name": "P", "tone": "neutral", "version": 0}, "start at 1"),
        (
            {"name": "P", "tone": "neutral", "updated_at": datetime(2026, 12, 1)},
            "timezone",
        ),
    ],
)
def test_invalid_personas_are_rejected(kwargs: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Persona(**kwargs)  # type: ignore[arg-type]
