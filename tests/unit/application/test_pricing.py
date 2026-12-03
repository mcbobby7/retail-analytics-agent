"""Rough per-call cost from token counts."""

import pytest

from retail_agent.application.pricing import estimate_cost_usd, price_for


def test_lite_models_get_the_lite_price_not_the_flash_one() -> None:
    lite, flash = price_for("gemini-3.5-flash-lite"), price_for("gemini-3.8-flash")

    assert lite is not None and flash is not None
    assert lite.input_per_million < flash.input_per_million


def test_cost_is_tokens_times_price() -> None:
    assert estimate_cost_usd("gemini-3.8-flash", 1_000_000, 0) == pytest.approx(0.30)
    assert estimate_cost_usd("gemini-3.8-flash", 0, 1_000_000) == pytest.approx(2.50)


def test_unknown_models_count_as_free() -> None:
    assert estimate_cost_usd("fake", 10_000, 10_000) == 0.0
