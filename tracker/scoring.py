"""Scores that rank the watchlist. Pure functions: no network, and the time is always passed in."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from statistics import fmean
from typing import Literal

import pandas as pd

from tracker.config import (
    ATR_DAYS,
    DAY_GATE_ATR_FRACTION,
    DAY_GATE_RVOL,
    DAY_MIN_DOLLAR_VOLUME,
    DAY_MIN_HISTORY,
    DAY_MOVE_FULL,
    DAY_PICKS,
    DAY_POINTS,
    DAY_RANGE_FULL,
    DAY_RVOL_FULL,
    DOLLAR_VOLUME_DAYS,
    EARNINGS_FLAG_DAYS,
    EXTENDED_ABOVE_MA50,
    FALLBACK_RVOL_DAYS,
    RET_3M_DAYS,
    RET_6M_DAYS,
    RVOL_LOOKBACK_SESSIONS,
    SENTIMENT_MIN_HEADLINES,
    SENTIMENT_WORD_CUTOFF,
    TREND_DISTANCE_FULL,
    TREND_MIN_HISTORY,
    TREND_PICKS,
    TREND_WEIGHTS,
    Ticker,
)
from tracker.market import AFTER_CLOSE, ET, Session, latest_session_date, session_at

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


# --- Day-trade picks: in play today -------------------------------------------


@dataclass
class DayResult:
    symbol: str
    status: Literal["ranked", "too_new", "illiquid", "no_data"]
    price: float | None = None
    prev_close: float | None = None
    move: float | None = None
    rvol: float | None = None
    atr_pct: float | None = None
    score: float | None = None
    rvol_from_yesterday: bool = False
    catalyst: bool = False
    passes_gate: bool = False
    reason: str = ""


def _clamp01(value: float) -> float:
    return min(max(value, 0.0), 1.0)


def _completed(daily: pd.DataFrame, session_date: date) -> pd.DataFrame:
    """The daily bars dated before the session being scored."""
    return daily[daily.index.date < session_date]


def atr_pct(daily: pd.DataFrame, before: date, n: int = ATR_DAYS) -> float:
    """Typical daily range: mean true range of the last n bars before `before`, over the last of those closes."""
    bars = _completed(daily, before)
    prev_close = bars["close"].shift(1)
    true_range = pd.concat(
        [bars["high"] - bars["low"], (bars["high"] - prev_close).abs(), (bars["low"] - prev_close).abs()], axis=1
    ).max(axis=1)
    return float(true_range.iloc[-n:].mean() / bars["close"].iloc[-1])


def relative_volume(
    intraday: pd.DataFrame, session_date: date, now: datetime, lookback: int = RVOL_LOOKBACK_SESSIONS
) -> float | None:
    """The session's volume so far over the average volume by the same clock time in earlier sessions.

    None when the session has no volume yet or there are no earlier sessions to compare with.
    """
    now_et = now.astimezone(ET)
    clock = min(now_et.time(), AFTER_CLOSE) if now_et.date() == session_date else AFTER_CLOSE
    dates = intraday.index.date
    earlier_sessions = sorted({d for d in dates if d < session_date})[-lookback:]
    by_clock = intraday.index.time < clock
    volume_by_date = intraday["volume"][by_clock].groupby(dates[by_clock]).sum()
    so_far = float(volume_by_date.get(session_date, 0.0))
    if not earlier_sessions or so_far <= 0:
        return None
    usual = fmean(float(volume_by_date.get(d, 0.0)) for d in earlier_sessions)
    return so_far / usual if usual > 0 else None


def fallback_rvol(daily: pd.DataFrame, session_date: date, days: int = FALLBACK_RVOL_DAYS) -> float | None:
    """The last completed day's volume over the average of the `days` before it."""
    volumes = _completed(daily, session_date)["volume"]
    usual = volumes.iloc[-1 - days : -1].mean() if len(volumes) > 1 else 0.0
    return float(volumes.iloc[-1] / usual) if usual > 0 else None


def day_gate(move: float, rvol: float | None, atr_pct: float) -> bool:
    """Something unusual is happening: a move of half the typical range, or clearly heavy volume."""
    return abs(move) >= DAY_GATE_ATR_FRACTION * atr_pct or (rvol is not None and rvol >= DAY_GATE_RVOL)


def day_score(move: float, rvol: float | None, atr_pct: float, catalyst: bool) -> float:
    """0-100 "in play" score; direction-neutral, and unknown relative volume earns nothing."""
    points = DAY_POINTS
    rvol_part = 0.0 if rvol is None else _clamp01((rvol - 1) / (DAY_RVOL_FULL - 1))
    return (
        points["move"] * _clamp01(abs(move) / DAY_MOVE_FULL)
        + points["rvol"] * rvol_part
        + points["range"] * _clamp01(atr_pct / DAY_RANGE_FULL)
        + points["catalyst"] * catalyst
    )


def day_reason(r: DayResult, ticker: Ticker, session: Session) -> str:
    """The one-line plain-English explanation shown beside a day-trade score."""
    if r.status == "no_data":
        return "no data"
    if r.status == "too_new":
        return "too new to rank"
    if r.status == "illiquid":
        return "too thinly traded to rank"
    parts = []
    if ticker.kind == "leveraged" and ticker.tracks:
        parts.append(ticker.tracks)
    parts.append(f"{'▲' if r.move >= 0 else '▼'} {r.move:+.1%}" + (" pre-mkt" if session == "pre" else ""))
    if r.rvol is not None:
        parts.append(f"RVOL {r.rvol:.1f}×" + (" (yesterday)" if r.rvol_from_yesterday else ""))
    parts.append(f"moves ~{r.atr_pct:.1%}/day")
    if r.catalyst:
        parts.append("news")
    return " · ".join(parts)


def _last_price(daily: pd.DataFrame, intraday: pd.DataFrame | None, now: datetime) -> float | None:
    """The last intraday close at or before now, else the last daily close."""
    if intraday is not None:
        closes = intraday["close"][intraday.index <= now].dropna()
        if not closes.empty:
            return float(closes.iloc[-1])
    closes = daily["close"].dropna()
    return None if closes.empty else float(closes.iloc[-1])


def _day_result(
    ticker: Ticker,
    daily: pd.DataFrame | None,
    intraday: pd.DataFrame | None,
    catalyst: bool,
    session_date: date,
    now: datetime,
) -> DayResult:
    if daily is None:
        return DayResult(ticker.symbol, "no_data")
    price = _last_price(daily, intraday, now)
    completed = _completed(daily, session_date).dropna(subset=["close"])
    if price is None or completed.empty:
        return DayResult(ticker.symbol, "no_data", price=price)
    prev_close = float(completed["close"].iloc[-1])
    result = DayResult(ticker.symbol, "ranked", price=price, prev_close=prev_close, move=price / prev_close - 1)
    if len(completed) < DAY_MIN_HISTORY:
        result.status = "too_new"
        return result
    dollar_volume = (completed["close"] * completed["volume"]).iloc[-DOLLAR_VOLUME_DAYS:].mean()
    if not dollar_volume >= DAY_MIN_DOLLAR_VOLUME:
        result.status = "illiquid"
        return result
    result.rvol = None if intraday is None else relative_volume(intraday, session_date, now)
    if result.rvol is None:
        result.rvol = fallback_rvol(completed, session_date)
        result.rvol_from_yesterday = result.rvol is not None
    result.atr_pct = atr_pct(completed, session_date)
    result.catalyst = catalyst
    result.passes_gate = day_gate(result.move, result.rvol, result.atr_pct)
    result.score = day_score(result.move, result.rvol, result.atr_pct, catalyst)
    return result


def score_day(
    tickers: Iterable[Ticker],
    daily: Mapping[str, pd.DataFrame],
    intraday: Mapping[str, pd.DataFrame],
    catalysts: Mapping[str, bool],
    now: datetime,
) -> list[DayResult]:
    """Score every ticker for the latest session; ranked names come first by score, the rest keep watchlist order."""
    session_date = latest_session_date(now)
    session = session_at(now)
    results = []
    for t in tickers:
        r = _day_result(
            t, daily.get(t.symbol), intraday.get(t.symbol), bool(catalysts.get(t.symbol)), session_date, now
        )
        r.reason = day_reason(r, t, session)
        results.append(r)
    ranked = [r for r in results if r.status == "ranked"]
    unranked = [r for r in results if r.status != "ranked"]
    return sorted(ranked, key=lambda r: r.score, reverse=True) + unranked


def day_picks(results: Iterable[DayResult]) -> list[DayResult]:
    """The few names most in play that pass the gate; none on a quiet day."""
    passing = [r for r in results if r.passes_gate]
    return sorted(passing, key=lambda r: r.score, reverse=True)[:DAY_PICKS]
