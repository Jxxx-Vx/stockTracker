"""Scores that rank the watchlist. Pure functions: no network, and the time is always passed in."""

import math
from collections.abc import Iterable, Mapping, Sequence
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
    DIP_ARMED_DAYS,
    DIP_DROP_ATR,
    DIP_DROP_DAYS,
    DIP_DROP_HIGH_DAYS,
    DIP_DROP_PCT,
    DIP_LOW_DAYS,
    DIP_MA200_LOOKBACK,
    DIP_MA_DAYS,
    DOLLAR_VOLUME_DAYS,
    EARNINGS_FLAG_DAYS,
    EXTENDED_ABOVE_MA50,
    FALLBACK_RVOL_DAYS,
    HIGH_52W_DAYS,
    ON_DECK_LOW_DAYS,
    RET_3M_DAYS,
    RET_6M_DAYS,
    RSI_DAYS,
    RVOL_LOOKBACK_SESSIONS,
    SENTIMENT_MIN_HEADLINES,
    SETUP_MA50_LOOKBACK,
    STRENGTH_FULL_EXCESS,
    TREND_DISTANCE_FULL,
    TREND_MIN_HISTORY,
    TREND_PICKS,
    TREND_WEIGHTS,
    Ticker,
)
from tracker.market import AFTER_CLOSE, ET, Session, latest_session_date, session_at
from tracker.news import tone_word
from tracker.setups import setup_label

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
    setup: str = ""
    ma50_prev: float | None = None  # the 50-day average SETUP_MA50_LOOKBACK sessions ago
    atr: float | None = None  # typical daily range in dollars, from the bars before today
    low_20d: float | None = None  # lowest low of the last ON_DECK_LOW_DAYS bars before today
    avg_return: float | None = None  # mean of the 3- and 6-month returns
    bench_avg: float | None = None  # the same for the Nasdaq (QQQ)
    excess: float | None = None  # avg_return - bench_avg
    strength: float = 50.0
    # Dip inputs (A21), all None unless ranked. Closes are adj_close; the 10-day low uses the raw lows.
    rsi: float | None = None  # RSI14 (Wilder) over the same closes as price
    ma20: float | None = None  # the 20-day average, taken like the 50-day
    ma200_prev: float | None = None  # the 200-day average DIP_MA200_LOOKBACK sessions ago
    low_10d: float | None = None  # lowest low of the last DIP_LOW_DAYS bars, today's included
    last_close: float | None = None  # the last completed close (dated before today)
    prior_close: float | None = None  # the completed close before that
    # Rebound and discount inputs, all None unless ranked. Highs are dividend-adjusted like the closes.
    drop: dict | None = None  # the sharpest DIP_DROP_DAYS-day fall in the last DIP_ARMED_DAYS sessions (sharp_drop)
    drop_high: float | None = None  # the highest high in the DIP_DROP_HIGH_DAYS bars up to the 10-day low's bar
    high_52w: float | None = None  # the highest high of the last HIGH_52W_DAYS bars
    high_all: float | None = None  # the highest high in the price history the app holds (5 years)
    high_all_date: str | None = None


def trend_checks(price: float, ma50: float, ma200: float) -> list[tuple[str, float, float]]:
    """The four trend checks as (label, points earned, points possible); their points add up to the trend component."""
    each = 25.0  # a quarter of the 0-100 trend component
    distance = min(max((price / ma200 - 1) / TREND_DISTANCE_FULL, 0.0), 1.0)
    return [
        ("Price above the 50-day", each * (price > ma50), each),
        ("Price above the 200-day", each * (price > ma200), each),
        ("50-day above the 200-day", each * (ma50 > ma200), each),
        ("Distance above the 200-day", each * distance, each),
    ]


def trend_component(price: float, ma50: float, ma200: float) -> float:
    """0-100: 25 each for price > MA50, price > MA200, MA50 > MA200, plus up to 25 for distance above MA200."""
    return sum(points for _, points, _ in trend_checks(price, ma50, ma200))


def momentum_percentiles(avg_returns: dict[str, float]) -> dict[str, float]:
    """Percentile rank of each name's average return: lowest 0, highest 100, ties share a rank."""
    count = len(avg_returns)
    if count == 1:
        return dict.fromkeys(avg_returns, 50.0)
    ranks = pd.Series(avg_returns, dtype=float).rank(method="average")
    return {symbol: float((rank - 1) / (count - 1) * 100) for symbol, rank in ranks.items()}


def momentum_ranks(avg_returns: dict[str, float]) -> dict[str, int]:
    """Each name's place by average return, 1 = best ("rank 1 of 17"); ties share the better place."""
    ranks = pd.Series(avg_returns, dtype=float).rank(method="min", ascending=False)
    return {symbol: int(rank) for symbol, rank in ranks.items()}


def strength_component(avg_return: float, bench_avg: float | None) -> float:
    """0-100 strength vs the Nasdaq: 50 at par, 100 at STRENGTH_FULL_EXCESS ahead, 0 at the same behind.

    A neutral 50 when there is no benchmark to compare with.
    """
    if bench_avg is None:
        return 50.0
    gap = (avg_return - bench_avg) / STRENGTH_FULL_EXCESS
    return 50 + 50 * min(max(gap, -1.0), 1.0)


def sentiment_component(compounds: list[float]) -> float:
    """0-100 news tone; neutral 50 when there are too few headlines to judge."""
    if len(compounds) < SENTIMENT_MIN_HEADLINES:
        return 50.0
    return 50 + 50 * fmean(compounds)


def sentiment_word(compounds: list[float]) -> str:
    """The news tone in words: tone_word of the mean compound, or LITTLE_NEWS with too few headlines to judge."""
    if len(compounds) < SENTIMENT_MIN_HEADLINES:
        return LITTLE_NEWS
    return tone_word(fmean(compounds))


def rsi_wilder(closes: Sequence[float] | pd.Series, n: int = RSI_DAYS) -> float | None:
    """Wilder's RSI over the closes: 0-100, or None with fewer than n + 1 closes.

    The first averages are the plain mean of the first n changes; each later change smooths them as
    avg = (avg * (n - 1) + change) / n. 100 when there are gains and no losses, 50 when nothing moved.
    """
    values = [float(close) for close in closes]
    if len(values) < n + 1:
        return None
    changes = [after - before for before, after in zip(values, values[1:])]
    avg_gain = fmean(max(change, 0.0) for change in changes[:n])
    avg_loss = fmean(max(-change, 0.0) for change in changes[:n])
    for change in changes[n:]:
        avg_gain = (avg_gain * (n - 1) + max(change, 0.0)) / n
        avg_loss = (avg_loss * (n - 1) + max(-change, 0.0)) / n
    if avg_loss == 0:
        return 50.0 if avg_gain == 0 else 100.0
    return 100 - 100 / (1 + avg_gain / avg_loss)


def _finite(value: float) -> float | None:
    """The value as a float, or None when it is NaN or infinite (the snapshot stays strict JSON)."""
    value = float(value)
    return value if math.isfinite(value) else None


def trend_total(trend: float, momentum: float, strength: float, sentiment: float) -> float:
    weights = TREND_WEIGHTS
    return (
        weights["trend"] * trend
        + weights["momentum"] * momentum
        + weights["strength"] * strength
        + weights["sentiment"] * sentiment
    )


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
    parts = [averages, f"6-mo {r.ret_6m:+.0%}"]
    if r.excess is not None:
        parts.append(_nasdaq_gap(r.excess))
    return " · ".join([*parts, news])


def _nasdaq_gap(excess: float) -> str:
    """The reason's Nasdaq piece: "beats Nasdaq by 12%", "trails Nasdaq by 5%", or "matches Nasdaq" at 0%."""
    gap = f"{abs(excess):.0%}"
    if gap == "0%":
        return "matches Nasdaq"
    return f"{'beats' if excess > 0 else 'trails'} Nasdaq by {gap}"


def _trend_result(
    ticker: Ticker, frame: pd.DataFrame | None, earnings_date: date | None, today: date, bench_avg: float | None
) -> TrendResult:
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
    ma50_prev = float(closes.iloc[-50 - SETUP_MA50_LOOKBACK : -SETUP_MA50_LOOKBACK].mean())
    ret_3m = price / float(closes.iloc[-1 - RET_3M_DAYS]) - 1
    ret_6m = price / float(closes.iloc[-1 - RET_6M_DAYS]) - 1
    avg_return = (ret_3m + ret_6m) / 2
    lookback = DIP_MA200_LOOKBACK
    completed = _completed(frame, today)["adj_close"].dropna()
    return TrendResult(
        ticker.symbol,
        "ranked",
        price=price,
        ma50=ma50,
        ma200=ma200,
        ret_3m=ret_3m,
        ret_6m=ret_6m,
        trend=trend_component(price, ma50, ma200),
        passes_gate=price > ma200,
        flags=trend_flags(price, ma50, earnings_date, today),
        setup=setup_label(price, ma50, ma200, ma50_prev),
        ma50_prev=ma50_prev,
        atr=atr_dollars(frame, today),
        low_20d=float(_completed(frame, today)["low"].iloc[-ON_DECK_LOW_DAYS:].min()),
        avg_return=avg_return,
        bench_avg=bench_avg,
        excess=None if bench_avg is None else avg_return - bench_avg,
        strength=strength_component(avg_return, bench_avg),
        rsi=rsi_wilder(closes),
        ma20=float(closes.iloc[-DIP_MA_DAYS:].mean()),
        ma200_prev=float(closes.iloc[-200 - lookback : -lookback].mean()) if len(closes) >= 200 + lookback else None,
        low_10d=_finite(frame["low"].dropna().iloc[-DIP_LOW_DAYS:].min()),
        last_close=float(completed.iloc[-1]) if len(completed) >= 2 else None,
        prior_close=float(completed.iloc[-2]) if len(completed) >= 2 else None,
        drop=sharp_drop(frame),
        drop_high=drop_high(frame),
        **highs(frame),
    )


def _adjusted_highs(frame: pd.DataFrame) -> pd.Series:
    """Each bar's high on the adjusted-close scale (high × adj_close / close), so it compares with the price."""
    ratio = (frame["adj_close"] / frame["close"]).where(frame["close"] > 0)
    return (frame["high"] * ratio.fillna(1.0)).dropna()


def highs(frame: pd.DataFrame) -> dict:
    """The 52-week high (the last HIGH_52W_DAYS bars, or all of them when there are fewer) and the highest high in
    the history held, with its date; None where there are no highs."""
    adjusted = _adjusted_highs(frame)
    if adjusted.empty:
        return {"high_52w": None, "high_all": None, "high_all_date": None}
    return {
        "high_52w": _finite(adjusted.iloc[-HIGH_52W_DAYS:].max()),
        "high_all": _finite(adjusted.max()),
        "high_all_date": adjusted.idxmax().date().isoformat(),
    }


def _true_range(frame: pd.DataFrame) -> pd.Series:
    prev_close = frame["close"].shift(1)
    return pd.concat(
        [frame["high"] - frame["low"], (frame["high"] - prev_close).abs(), (frame["low"] - prev_close).abs()], axis=1
    ).max(axis=1)


def sharp_drop(frame: pd.DataFrame) -> dict | None:
    """The rebound plan's trigger: the sharpest DIP_DROP_DAYS-day fall among the last DIP_ARMED_DAYS + 1 bars
    (today's included) that is DIP_DROP_ATR typical day's ranges or DIP_DROP_PCT or more.

    Each bar's fall is its close against the close DIP_DROP_DAYS bars before, over the ATR(14) of that bar.
    Returns {"date", "days_ago", "pct", "atr_multiple"} (days_ago 0 is the latest bar), or None when none qualifies.
    """
    bars = frame.dropna(subset=["high", "low", "close"])
    if len(bars) < DIP_DROP_DAYS + 15:
        return None
    atr = _true_range(bars).rolling(14).mean()
    closes = bars["close"]
    fall = closes - closes.shift(DIP_DROP_DAYS)
    pct = closes / closes.shift(DIP_DROP_DAYS) - 1
    found = None
    for back in range(min(DIP_ARMED_DAYS + 1, len(bars))):
        i = len(bars) - 1 - back
        a, f, r = atr.iloc[i], fall.iloc[i], pct.iloc[i]
        if not (math.isfinite(a) and math.isfinite(f) and math.isfinite(r)) or a <= 0:
            continue
        multiple = f / a
        if (multiple <= -DIP_DROP_ATR or r <= -DIP_DROP_PCT) and (found is None or multiple < found["atr_multiple"]):
            found = {"date": bars.index[i].date().isoformat(), "days_ago": back, "pct": float(r),
                     "atr_multiple": float(multiple)}
    return found


def drop_high(frame: pd.DataFrame) -> float | None:
    """Where the latest fall started: the highest high of the DIP_DROP_HIGH_DAYS bars up to and including the bar
    that made the DIP_LOW_DAYS-day low (raw prices, like that low)."""
    bars = frame.dropna(subset=["high", "low"])
    if len(bars) < DIP_LOW_DAYS:
        return None
    lows = bars["low"].iloc[-DIP_LOW_DAYS:]
    at = bars.index.get_loc(lows.idxmin())
    return _finite(bars["high"].iloc[max(0, at - DIP_DROP_HIGH_DAYS + 1): at + 1].max())


def score_trend(
    tickers: Iterable[Ticker],
    daily: Mapping[str, pd.DataFrame],
    compounds: Mapping[str, list[float]],
    earnings: Mapping[str, date | None],
    today: date,
    bench_avg: float | None = None,
) -> list[TrendResult]:
    """Score every ticker; ranked names come first by total, the rest keep watchlist order.

    `bench_avg` is the Nasdaq's (QQQ's) average 3- and 6-month return; without it strength is a neutral 50.
    """
    results = [_trend_result(t, daily.get(t.symbol), earnings.get(t.symbol), today, bench_avg) for t in tickers]
    ranked = [r for r in results if r.status == "ranked"]
    momentum = momentum_percentiles({r.symbol: r.avg_return for r in ranked})
    for r in results:
        headlines = compounds.get(r.symbol, [])
        r.sentiment = sentiment_component(headlines)
        r.headline_count = len(headlines)
        r.news_word = sentiment_word(headlines)
        if r.status == "ranked":
            r.momentum = momentum[r.symbol]
            r.total = trend_total(r.trend, r.momentum, r.strength, r.sentiment)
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
    atr: float | None = None  # the same typical range in dollars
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


def atr_dollars(daily: pd.DataFrame, before: date, n: int = ATR_DAYS) -> float:
    """Typical daily range in dollars: the mean true range of the last n bars dated before `before`."""
    bars = _completed(daily, before)
    prev_close = bars["close"].shift(1)
    true_range = pd.concat(
        [bars["high"] - bars["low"], (bars["high"] - prev_close).abs(), (bars["low"] - prev_close).abs()], axis=1
    ).max(axis=1)
    return float(true_range.iloc[-n:].mean())


def atr_pct(daily: pd.DataFrame, before: date, n: int = ATR_DAYS) -> float:
    """Typical daily range as a fraction: atr_dollars over the last of those bars' closes."""
    return atr_dollars(daily, before, n) / float(_completed(daily, before)["close"].iloc[-1])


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
    """The last completed day's volume over the average of the `days` before it.

    None when either is missing (NaN) or not positive.
    """
    volumes = _completed(daily, session_date)["volume"]
    if len(volumes) < 2:
        return None
    last, usual = float(volumes.iloc[-1]), float(volumes.iloc[-1 - days : -1].mean())
    return last / usual if last > 0 and usual > 0 else None


def day_gate_checks(move: float, rvol: float | None, atr_pct: float) -> tuple[bool, bool]:
    """The gate's two tests: (moved at least half the typical range, volume clearly heavy).

    Unknown relative volume fails the volume test.
    """
    return abs(move) >= DAY_GATE_ATR_FRACTION * atr_pct, rvol is not None and rvol >= DAY_GATE_RVOL


def day_gate(move: float, rvol: float | None, atr_pct: float) -> bool:
    """Something unusual is happening: either test of day_gate_checks passes."""
    return any(day_gate_checks(move, rvol, atr_pct))


def day_points(move: float, rvol: float | None, atr_pct: float, catalyst: bool) -> dict[str, float]:
    """The points each part of the in-play score earns, keyed like DAY_POINTS (which holds each part's maximum).

    Direction-neutral, and unknown relative volume earns nothing.
    """
    points = DAY_POINTS
    rvol_part = 0.0 if rvol is None else _clamp01((rvol - 1) / (DAY_RVOL_FULL - 1))
    return {
        "move": points["move"] * _clamp01(abs(move) / DAY_MOVE_FULL),
        "rvol": points["rvol"] * rvol_part,
        "range": points["range"] * _clamp01(atr_pct / DAY_RANGE_FULL),
        "catalyst": points["catalyst"] * float(catalyst),
    }


def day_score(move: float, rvol: float | None, atr_pct: float, catalyst: bool) -> float:
    """0-100 "in play" score: the sum of day_points."""
    return sum(day_points(move, rvol, atr_pct, catalyst).values())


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


def day_move(daily: pd.DataFrame | None, intraday: pd.DataFrame | None, session_date: date, now: datetime) -> float | None:
    """The latest price against the last close before the session, as a day row's move; None without both."""
    if daily is None:
        return None
    price = _last_price(daily, intraday, now)
    closes = _completed(daily, session_date)["close"].dropna()
    if price is None or closes.empty:
        return None
    return price / float(closes.iloc[-1]) - 1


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
    result.atr = atr_dollars(completed, session_date)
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
