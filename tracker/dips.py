"""Dip buys (addendum A21): quality names that dropped hard and show a first sign of bouncing. Pure functions."""

import math
from collections.abc import Iterable
from dataclasses import dataclass

from tracker.config import (
    DIP_MA200_FLOOR,
    DIP_MA200_FULL,
    DIP_MA200_LOOKBACK,
    DIP_PICKS,
    DIP_POINTS,
    DIP_RSI_FULL,
    DIP_RSI_MAX,
    DIP_STRETCH_ATR,
)
from tracker.plans import _EPS, money
from tracker.scoring import TrendResult, _clamp01

DIP_TAG = "against the trend"
CHECK_LABELS = ("Oversold", "Long-term intact", "News not negative", "Bounce")
NEGATIVE = "negative"  # the tone_word that fails the news check
NO_READING = "no reading"


@dataclass
class DipResult:
    symbol: str
    qualifies: bool  # all four A21 checks hold
    score: float | None  # 0-100; None when an input is missing
    points: dict[str, float]  # keyed like DIP_POINTS
    checks: list[dict]  # [{"label", "ok", "text"}] in CHECK_LABELS order
    reason: str
    rsi: float | None = None


def _number(value: float | None) -> float | None:
    """The value, or None when it is missing or not finite."""
    return None if value is None or not math.isfinite(value) else float(value)


def _check(label: str, ok: bool, text: str) -> dict:
    return {"label": label, "ok": bool(ok), "text": text}


def _sign(holds: bool, inclusive: str) -> str:
    """The comparison as shown: the inclusive sign when it holds, the strict opposite when it doesn't."""
    return inclusive if holds else {"≤": ">", "≥": "<"}[inclusive]


def dip_result(
    symbol: str,
    *,
    price: float | None,
    ma50: float | None,
    ma200: float | None,
    ma200_prev: float | None,
    atr: float | None,
    rsi: float | None,
    sentiment: float,
    news_word: str,
    last_close: float | None,
    prior_close: float | None,
) -> DipResult:
    """A21's four checks and the 0-100 dip score. The points are scored whether or not the name qualifies."""
    price, ma50, ma200, atr, rsi = (_number(v) for v in (price, ma50, ma200, atr, rsi))
    ma200_prev, last_close, prior_close = (_number(v) for v in (ma200_prev, last_close, prior_close))
    if None in (price, ma50, ma200, atr, rsi):
        checks = [_check(label, False, NO_READING) for label in CHECK_LABELS]
        return DipResult(symbol, False, None, {}, checks, "not enough data for a dip reading", rsi)

    stretch = ma50 - DIP_STRETCH_ATR * atr
    rsi_ok, stretch_ok = rsi <= DIP_RSI_MAX + _EPS, price <= stretch + _EPS
    oversold = _check(
        CHECK_LABELS[0],
        rsi_ok and stretch_ok,
        f"RSI {rsi:.1f} {_sign(rsi_ok, '≤')} {DIP_RSI_MAX:g} and price {money(price)} {_sign(stretch_ok, '≤')} "
        f"{money(stretch)}, the 50-day {money(ma50)} − {DIP_STRETCH_ATR:g} × ATR {money(atr)}",
    )

    rising = ma200_prev is not None and ma200 > ma200_prev
    share = price / ma200
    floor_ok = price >= DIP_MA200_FLOOR * ma200 - _EPS
    if ma200_prev is None:
        then = f"(no reading {DIP_MA200_LOOKBACK} sessions ago)"
    else:
        then = f"({money(ma200)} vs {money(ma200_prev)} {DIP_MA200_LOOKBACK} sessions ago)"
    long_term = _check(
        CHECK_LABELS[1],
        rising or floor_ok,
        f"200-day {'rising' if rising else 'not rising'} {then} · price {share:.1%} of it "
        f"(needs {DIP_MA200_FLOOR:.0%})",
    )

    news = _check(CHECK_LABELS[2], news_word != NEGATIVE, f"news tone: {news_word}")

    bounced = last_close is not None and prior_close is not None and last_close > prior_close
    if last_close is None or prior_close is None:
        bounce_text = "not enough completed closes"
    else:
        bounce_text = f"last close {money(last_close)} vs {money(prior_close)} before it"
    bounce = _check(CHECK_LABELS[3], bounced, bounce_text)

    points = {
        "oversold": DIP_POINTS["oversold"] * _clamp01((DIP_RSI_MAX - rsi) / DIP_RSI_FULL),
        "long_term": DIP_POINTS["long_term"] * _clamp01((share - DIP_MA200_FLOOR) / DIP_MA200_FULL),
        "news": DIP_POINTS["news"] * sentiment / 100,
        "bounce": DIP_POINTS["bounce"] * float(bounced),
    }
    checks = [oversold, long_term, news, bounce]
    reason = " · ".join(
        [
            f"RSI {rsi:.0f}",
            f"{price / ma50 - 1:+.0%} vs 50-day",
            f"{share - 1:+.0%} vs 200-day",
            "bounced" if bounced else "no bounce yet",
        ]
    )
    return DipResult(symbol, all(c["ok"] for c in checks), sum(points.values()), points, checks, reason, rsi)


def _best_first(results: Iterable[DipResult]) -> list[DipResult]:
    """By score, best first; no score last."""
    return sorted(results, key=lambda r: (r.score is None, -(r.score or 0.0)))


def score_dips(trend: Iterable[TrendResult]) -> list[DipResult]:
    """A dip reading for every ranked trend row (non-leveraged, 200+ days).

    Qualifying names first, then the rest; each group by score, best first.
    """
    results = [
        dip_result(
            r.symbol,
            price=r.price,
            ma50=r.ma50,
            ma200=r.ma200,
            ma200_prev=r.ma200_prev,
            atr=r.atr,
            rsi=r.rsi,
            sentiment=r.sentiment,
            news_word=r.news_word,
            last_close=r.last_close,
            prior_close=r.prior_close,
        )
        for r in trend
        if r.status == "ranked"
    ]
    return _best_first(r for r in results if r.qualifies) + _best_first(r for r in results if not r.qualifies)


def dip_picks(results: Iterable[DipResult]) -> list[DipResult]:
    """The Dip buys: the top DIP_PICKS qualifying names by score; fewer when fewer qualify."""
    return _best_first(r for r in results if r.qualifies)[:DIP_PICKS]
