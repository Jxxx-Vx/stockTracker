import pytest

from tracker.scoring import TrendResult
from tracker.setups import (
    BREAKING_DOWN,
    DOWNTREND,
    NEAR_200,
    ON_DECK_SETUPS,
    PICK_SETUPS,
    PULLBACK,
    TURNING_UP,
    UPTREND,
    on_deck,
    setup_label,
)


def test_label_names():
    assert (UPTREND, PULLBACK, NEAR_200, TURNING_UP, DOWNTREND, BREAKING_DOWN) == (
        "Uptrend",
        "Pullback in uptrend",
        "Near the 200-day",
        "Turning up",
        "Downtrend",
        "Breaking down",
    )
    assert PICK_SETUPS == (UPTREND, PULLBACK) and ON_DECK_SETUPS == (NEAR_200, TURNING_UP)


@pytest.mark.parametrize(
    "price, ma50, ma200, ma50_prev, label",
    [
        (110, 100, 90, 99, "Uptrend"),
        (95, 100, 90, 99, "Pullback in uptrend"),
        (100, 100, 90, 99, "Pullback in uptrend"),  # price equal to the 50-day
        (96, 110, 100, 111, "Near the 200-day"),
        (95, 110, 100, 111, "Near the 200-day"),  # exactly 0.95 × the 200-day
        (100, 110, 100, 111, "Near the 200-day"),  # price equal to the 200-day
        (90, 85, 100, 84, "Turning up"),
        (90, 85, 100, 86, "Breaking down"),  # above the 50-day, but the 50-day is falling
        (80, 90, 100, 91, "Downtrend"),
        (80, 105, 100, 106, "Breaking down"),  # below both, 50-day still above the 200-day
    ],
)
def test_setup_label(price, ma50, ma200, ma50_prev, label):
    assert setup_label(price, ma50, ma200, ma50_prev) == label


def test_on_deck_orders_by_total():
    results = [
        TrendResult("NEAR", "ranked", total=40, setup=NEAR_200),
        TrendResult("TURN", "ranked", total=55, setup=TURNING_UP),
        TrendResult("UP", "ranked", total=90, setup=UPTREND),
    ]
    assert [r.symbol for r in on_deck(results)] == ["TURN", "NEAR"]


def test_on_deck_skips_unranked_names():
    assert on_deck([TrendResult("NEW", "too_new"), TrendResult("LEV", "leveraged")]) == []
