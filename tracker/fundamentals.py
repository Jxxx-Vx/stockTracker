"""Valuation, quality and analyst numbers per stock from Yahoo's quote summary, fetched once per PT day.

Feeds the Best buys score (tracker.bestbuys). Every lookup can fail; a failure gives empty values (all None),
never an error, so a snapshot is always built. Only stocks are looked up: ETFs and leveraged funds have no
earnings, margins or analyst ratings.
"""

import logging
import math
from collections.abc import Callable
from datetime import date

import yfinance as yf

from tracker.config import Ticker

log = logging.getLogger("tracker.fundamentals")

# Our key: Yahoo's `info` field(s), first present wins.
FIELDS = {
    "forward_pe": ("forwardPE",),
    "trailing_pe": ("trailingPE",),
    "peg": ("pegRatio", "trailingPegRatio"),
    "profit_margin": ("profitMargins",),
    "free_cashflow": ("freeCashflow",),
    "debt_to_equity": ("debtToEquity",),
    "revenue_growth": ("revenueGrowth",),
    "earnings_growth": ("earningsGrowth",),
    "rec_mean": ("recommendationMean",),
    "analyst_count": ("numberOfAnalystOpinions",),
    "target_mean": ("targetMeanPrice",),
}

Fundamentals = dict[str, float | None]


def empty() -> Fundamentals:
    """Every field missing."""
    return dict.fromkeys(FIELDS)


def _number(value) -> float | None:
    """A finite number as a float; anything else (None, text, NaN, infinity) is None."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def from_info(info: dict | None) -> Fundamentals:
    """Our fields from a Yahoo `info` dict; a field that is missing or not a finite number is None."""
    info = info if isinstance(info, dict) else {}
    found = empty()
    for key, names in FIELDS.items():
        found[key] = next((n for n in (_number(info.get(name)) for name in names) if n is not None), None)
    return found


def yf_fundamentals(symbol: str) -> Fundamentals:
    """One stock's fundamentals from Yahoo; empty values when the lookup fails."""
    try:
        return from_info(yf.Ticker(symbol).info)
    except Exception:
        log.warning("%s: fundamentals lookup failed", symbol, exc_info=True)
        return empty()


def cached_fundamentals(
    tickers: tuple[Ticker, ...],
    today_pt: date,
    previous_meta: dict,
    fundamentals_for: Callable[[str], Fundamentals],
) -> dict[str, Fundamentals]:
    """Fundamentals per stock, looked up once per PT date: the previous snapshot's are reused on the same date,
    and only a stock it lacks is looked up. A lookup that raises gives empty values."""
    cached = {}
    if previous_meta.get("fundamentals_fetched_on") == today_pt.isoformat():
        cached = previous_meta.get("fundamentals") or {}
    found = {}
    for t in tickers:
        if t.kind != "stock":
            continue
        if t.symbol in cached:
            found[t.symbol] = empty() | {k: _number(v) for k, v in cached[t.symbol].items() if k in FIELDS}
            continue
        try:
            fetched = fundamentals_for(t.symbol) or {}
            found[t.symbol] = empty() | {k: _number(v) for k, v in fetched.items() if k in FIELDS}
        except Exception:
            log.warning("%s: fundamentals lookup failed", t.symbol, exc_info=True)
            found[t.symbol] = empty()
    return found
