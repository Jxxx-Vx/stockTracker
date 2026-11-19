"""Scores that rank the watchlist. Pure functions: no network, no clock."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from statistics import fmean
from typing import Literal

import pandas as pd

from tracker.config import (
    EARNINGS_FLAG_DAYS,
    EXTENDED_ABOVE_MA50,
    RET_3M_DAYS,
    RET_6M_DAYS,
    SENTIMENT_MIN_HEADLINES,
    SENTIMENT_WORD_CUTOFF,
    TREND_DISTANCE_FULL,
    TREND_MIN_HISTORY,
    TREND_PICKS,
    TREND_WEIGHTS,
    Ticker,
)

# --- Trend picks: holding weeks to months -------------------------------------

LITTLE_NEWS = "little news"


@dataclass
class TrendResult:
    symbol: str
    status: Literal["ranked", "too_new", "leveraged", "no_data"]
    price: float | None = None
    ma50: float | None = None
    ma200: float | None = None
    ret_3m: float | None = None
    ret_6m: float | None = None
    trend: float | None = None
    momentum: float | None = None
    total: float | None = None
    sentiment: float = 50.0
    headline_count: int = 0
    news_word: str = LITTLE_NEWS
    passes_gate: bool = False
    flags: list[str] = field(default_factory=list)
    reason: str = ""


def trend_component(price: float, ma50: float, ma200: float) -> float:
    """0-100: 25 each for price > MA50, price > MA200, MA50 > MA200, plus up to 25 for distance above MA200."""
    distance = (price / ma200 - 1) / TREND_DISTANCE_FULL
    return 25 * ((price > ma50) + (price > ma200) + (ma50 > ma200) + min(max(distance, 0.0), 1.0))


def momentum_percentiles(avg_returns: dict[str, float]) -> dict[str, float]:
    """Percentile rank of each name's average return: lowest 0, highest 100, ties share a rank."""
    count = len(avg_returns)
    if count == 1:
        return dict.fromkeys(avg_returns, 50.0)
    ranks = pd.Series(avg_returns, dtype=float).rank(method="average")
    return {symbol: float((rank - 1) / (count - 1) * 100) for symbol, rank in ranks.items()}


def sentiment_component(compounds: list[float]) -> float:
    """0-100 news tone; neutral 50 when there are too few headlines to judge."""
    if len(compounds) < SENTIMENT_MIN_HEADLINES:
        return 50.0
    return 50 + 50 * fmean(compounds)


def sentiment_word(compounds: list[float]) -> str:
    if len(compounds) < SENTIMENT_MIN_HEADLINES:
        return LITTLE_NEWS
    mean = fmean(compounds)
    if mean > SENTIMENT_WORD_CUTOFF:
        return "positive"
    if mean < -SENTIMENT_WORD_CUTOFF:
        return "negative"
    return "mixed"


def trend_total(trend: float, momentum: float, sentiment: float) -> float:
    weights = TREND_WEIGHTS
    return weights["trend"] * trend + weights["momentum"] * momentum + weights["sentiment"] * sentiment


def trend_flags(price: float, ma50: float, earnings_date: date | None, today: date) -> list[str]:
    """Warnings that are shown next to a name but never scored."""
    flags = []
    if earnings_date is not None:
        days = (earnings_date - today).days
        if days == 0:
            flags.append("earnings today")
        elif days == 1:
            flags.append("earnings in 1 day")
        elif 1 < days <= EARNINGS_FLAG_DAYS:
            flags.append(f"earnings in {days} days")
    extension = price / ma50 - 1
    if extension > EXTENDED_ABOVE_MA50:
        flags.append(f"extended: {extension:.0%} above 50-day")
    return flags


def trend_reason(r: TrendResult) -> str:
    """The one-line plain-English explanation shown beside a trend score."""
    if r.status == "no_data":
        return "no data"
    if r.status == "too_new":
        return "too new to rank"
    if r.status == "leveraged":
        return "leveraged: not ranked"
    if r.price <= r.ma200:
        averages = "below 200-day"
    elif r.price > r.ma50:
        averages = "above 50- & 200-day"
    else:
        averages = "above 200-day, below 50-day"
    news = LITTLE_NEWS if r.news_word == LITTLE_NEWS else f"news {r.news_word} ({r.headline_count})"
    return " · ".join([averages, f"6-mo {r.ret_6m:+.0%}", news])


def _trend_result(ticker: Ticker, frame: pd.DataFrame | None, earnings_date: date | None, today: date) -> TrendResult:
    """Everything about one name except momentum, which needs the whole ranked group."""
    closes = None if frame is None else frame["adj_close"].dropna()
    if closes is None or closes.empty:
        return TrendResult(ticker.symbol, "no_data")
    price = float(closes.iloc[-1])
    if ticker.kind == "leveraged":
        return TrendResult(ticker.symbol, "leveraged", price=price)
    if len(closes) < TREND_MIN_HISTORY:
        return TrendResult(ticker.symbol, "too_new", price=price)
    ma50 = float(closes.iloc[-50:].mean())
    ma200 = float(closes.iloc[-200:].mean())
    return TrendResult(
        ticker.symbol,
        "ranked",
        price=price,
        ma50=ma50,
        ma200=ma200,
        ret_3m=price / float(closes.iloc[-1 - RET_3M_DAYS]) - 1,
        ret_6m=price / float(closes.iloc[-1 - RET_6M_DAYS]) - 1,
        trend=trend_component(price, ma50, ma200),
        passes_gate=price > ma200,
        flags=trend_flags(price, ma50, earnings_date, today),
    )


def score_trend(
    tickers: Iterable[Ticker],
    daily: Mapping[str, pd.DataFrame],
    compounds: Mapping[str, list[float]],
    earnings: Mapping[str, date | None],
    today: date,
) -> list[TrendResult]:
    """Score every ticker; ranked names come first by total, the rest keep watchlist order."""
    results = [_trend_result(t, daily.get(t.symbol), earnings.get(t.symbol), today) for t in tickers]
    ranked = [r for r in results if r.status == "ranked"]
    momentum = momentum_percentiles({r.symbol: (r.ret_3m + r.ret_6m) / 2 for r in ranked})
    for r in results:
        headlines = compounds.get(r.symbol, [])
        r.sentiment = sentiment_component(headlines)
        r.headline_count = len(headlines)
        r.news_word = sentiment_word(headlines)
        if r.status == "ranked":
            r.momentum = momentum[r.symbol]
            r.total = trend_total(r.trend, r.momentum, r.sentiment)
        r.reason = trend_reason(r)
    unranked = [r for r in results if r.status != "ranked"]
    return sorted(ranked, key=lambda r: r.total, reverse=True) + unranked


def trend_picks(results: Iterable[TrendResult]) -> list[TrendResult]:
    """The best few names that pass the gate; fewer when fewer qualify."""
    passing = [r for r in results if r.passes_gate]
    return sorted(passing, key=lambda r: r.total, reverse=True)[:TREND_PICKS]
