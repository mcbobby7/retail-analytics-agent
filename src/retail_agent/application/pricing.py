"""Rough LLM cost per call, so traces and /stats can show what questions cost.

These are list prices in US dollars per million tokens, picked by model family
since model names change often. They're an estimate for spotting expensive
questions, not a bill: on the free tier the real cost is zero, and paid prices
change. Update the table when Google does.
"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Price:
    input_per_million: float
    output_per_million: float


# Checked in order, so the more specific name comes first.
PRICES: tuple[tuple[str, Price], ...] = (
    ("flash-lite", Price(0.10, 0.40)),
    ("flash", Price(0.30, 2.50)),
    ("pro", Price(1.25, 10.00)),
)


def price_for(model: str) -> Price | None:
    name = model.lower()
    return next((price for family, price in PRICES if family in name), None)


def estimate_cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    """What a call would cost at list price. Unknown models count as free."""
    price = price_for(model)
    if price is None:
        return 0.0
    return (
        input_tokens * price.input_per_million + output_tokens * price.output_per_million
    ) / 1_000_000
