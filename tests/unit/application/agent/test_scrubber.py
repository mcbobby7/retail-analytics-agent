"""The output scrubber: the last safety net before anything is shown."""

import pytest

from retail_agent.application.agent.scrubber import OutputScrubber

SCRUB = OutputScrubber()


@pytest.mark.parametrize(
    ("text", "expected", "kind"),
    [
        ("Contact jane.doe@example.com for details", "Contact [email hidden] for details", "email"),
        ("Call (555) 123-4567 today", "Call [phone hidden] today", "phone"),
        ("Call +1 555-123-4567", "Call [phone hidden]", "phone"),
        ("Reach them on 555-123-4567.", "Reach them on [phone hidden].", "phone"),
        ("Ships to 742 Evergreen Terrace Ave.", "Ships to [address hidden]", "address"),
        ("Lives at 7390 Julia Isle Apt. 12", "Lives at [address hidden]", "address"),
        ("Lives at 88 Kim Ports Suite 340, Texas", "Lives at [address hidden], Texas", "address"),
        ("Sent to 5 Oak Street Austin", "Sent to [address hidden] Austin", "address"),
        (
            "Ships to 742 Maple Street and buys jeans",
            "Ships to [address hidden] and buys jeans",
            "address",
        ),
        ("Last seen at 40.712776, -74.005974", "Last seen at [location hidden]", "coordinates"),
    ],
)
def test_personal_details_are_hidden(text: str, expected: str, kind: str) -> None:
    result = SCRUB.scrub(text)

    assert result.text == expected
    assert result.redactions == (kind,)
    assert result.changed


@pytest.mark.parametrize(
    "text",
    [
        "Revenue was $1,234,567.89 in Q3, up 12.5% on Q2.",
        "Top customers: C-3f9a2b71c0 ($950) and C-0a1b2c3d4e ($720).",
        "Email traffic brought in 18.2% of orders.",
        "There were 125 orders across 3,456 items in 2025-11.",
        "| Brand | Revenue |\n|---|---|\n| Levi's | 1,234,567 |",
        "Average order value went from 85.1234 to 92.5678.",
        "Order 1234567890 was the largest.",
        "We sold 120 Levi Trucker Way jackets.",
        "We sold 120 Ocean Avenue Women's Adjustable Pant last month.",
        "Top seller: 85 Luxury Lane Women's Cashmere Lined Leather Gloves.",
    ],
)
def test_normal_answers_are_left_alone(text: str) -> None:
    result = SCRUB.scrub(text)

    assert result.text == text
    assert not result.changed


def test_several_things_at_once_are_all_counted() -> None:
    result = SCRUB.scrub("a@b.com and c@d.org, phone 555.123.4567")

    assert result.redactions == ("email", "email", "phone")
