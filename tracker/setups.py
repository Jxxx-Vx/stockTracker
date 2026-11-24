"""Setup labels (addendum A6): where a rankable name stands against its 50- and 200-day averages."""

from collections.abc import Iterable
from typing import TYPE_CHECKING

from tracker.config import SETUP_NEAR_MA200

if TYPE_CHECKING:
    from tracker.scoring import TrendResult

UPTREND = "Uptrend"
PULLBACK = "Pullback in uptrend"
NEAR_200 = "Near the 200-day"
TURNING_UP = "Turning up"
DOWNTREND = "Downtrend"
BREAKING_DOWN = "Breaking down"

PICK_SETUPS = (UPTREND, PULLBACK)
ON_DECK_SETUPS = (NEAR_200, TURNING_UP)
SHORT_SETUPS = (DOWNTREND, BREAKING_DOWN)  # the trend short's setups


def setup_label(price: float, ma50: float, ma200: float, ma50_prev: float) -> str:
    """A6's table; the first matching rule wins. `ma50_prev` is the 50-day average ten sessions ago."""
    if price > ma50 and price > ma200:
        return UPTREND
    if ma50 >= price > ma200:
        return PULLBACK
    if SETUP_NEAR_MA200 * ma200 <= price <= ma200:
        return NEAR_200
    if ma50 < price < ma200 and ma50 > ma50_prev:
        return TURNING_UP
    if price < ma50 and price < ma200 and ma50 < ma200:
        return DOWNTREND
    return BREAKING_DOWN


def on_deck(results: Iterable["TrendResult"]) -> list["TrendResult"]:
    """Ranked names close to turning into picks, best total first."""
    deck = [r for r in results if r.status == "ranked" and r.setup in ON_DECK_SETUPS]
    return sorted(deck, key=lambda r: r.total, reverse=True)
