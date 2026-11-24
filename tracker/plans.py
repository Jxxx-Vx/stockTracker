"""Rule-based trade plans and which day trades are actionable picks (A10). Pure functions.

Four kinds of buy: day plans (A9), trend plans for uptrends and names near the 200-day (A9), dip plans that buy the
rebound after a sharp fall (A21, upgraded), and discount ladders for quality names well off their 52-week high.
Two kinds of short (side "short"): the trend short for Downtrend and Breaking-down names, and the day short, the
mirror of the day plans. Shorts are cash-secured (tracker.accounts); leveraged and inverse funds are never shorted,
and dip and discount plans stay long only. choose_plan picks the one that fits a ranked name best.
"""

import math
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from statistics import fmean, linear_regression
from typing import Literal

import pandas as pd

from tracker.config import (
    DIP_ENTRY_FACTOR,
    DIP_LOW_DAYS,
    DIP_MA_DAYS,
    DIP_MIN_REWARD_RISK,
    DIP_RETRACE,
    DIP_STOP_ATR,
    DIP_TIME_STOP_DAYS,
    DISCOUNT_ETF_MIN_BEST,
    DISCOUNT_LEVELS,
    DISCOUNT_MAX_DEPTH,
    DISCOUNT_MIN_ANALYSTS,
    DISCOUNT_MIN_QUALITY,
    DISCOUNT_PART_SOLD,
    DISCOUNT_STOP,
    DISCOUNT_TAKE_PART_AT,
    DISCOUNT_TIME_STOP_DAYS,
    DISCOUNT_TRAIL_ATR,
    ON_DECK_LOW_DAYS,
    ON_DECK_MAX_RISK,
    ON_DECK_TRIGGER_FACTOR,
    PLAN_BREAKOUT_FACTOR,
    PLAN_DOWN_STOP_ATR,
    PLAN_FALLBACK_TARGET_R,
    PLAN_MIN_BARS,
    PLAN_MIN_REWARD_RISK,
    PLAN_REACHABLE_ATR,
    PLAN_SLOPE_PER_HOUR,
    PLAN_UP_STOP_CHANGE_FRACTION,
    PLAN_WINDOW_MINUTES,
    SHORT_BREAK_FACTOR,
    SHORT_MAX_RISK,
    SHORT_RALLY_ATR,
    SHORT_STOP_ATR,
    SHORT_TARGET_R,
    TREND_BUY_NOW_WITHIN,
    TREND_STOP_BELOW_MA50_ATR,
    TREND_STOP_MIN_ATR,
)
from tracker.market import ET, REGULAR_OPEN, regular_close, session_at
from tracker.scoring import DayResult, day_picks
from tracker.setups import ON_DECK_SETUPS, PICK_SETUPS, SHORT_SETUPS

NO_VALID_PLAN = "No valid plan"
POOR_REWARD = "Skip: poor reward vs risk"
TOO_WIDE = "Wait: risk too wide"
_EPS = 1e-9  # float tolerance when a ratio sits exactly on its limit

# Each plan input in words, for the rule of a plan that can't be worked out.
TREND_INPUT_WORDS = {
    "price": "the price",
    "ma50": "the 50-day average",
    "ma200": "the 200-day average",
    "atr": "the typical day's range",
    "low_20d": f"the {ON_DECK_LOW_DAYS}-day low",
}
DAY_INPUT_WORDS = {
    "price": "the price",
    "vwap": "VWAP",
    "slope": "the slope",
    "window_low": "the recent low",
    "window_high": "the recent high",
    "avg_abs_change": "the average 5-minute move",
    "atr": "the typical day's range",
    "prev_close": "the previous close",
    "day_high": "the session high",
}
DIP_INPUT_WORDS = {
    "day_high": "today's high",
    "low_10d": f"the {DIP_LOW_DAYS}-day low",
    "atr": "the typical day's range",
    "ma20": f"the {DIP_MA_DAYS}-day average",
}
DISCOUNT_INPUT_WORDS = {"price": "the price", "high_52w": "the 52-week high", "atr": "the typical day's range"}
SHORT_INPUT_WORDS = {
    "price": "the price",
    "ma50": "the 50-day average",
    "atr": "the typical day's range",
    "low_20d": f"the {ON_DECK_LOW_DAYS}-day low",
}
DAY_SHORT_INPUT_WORDS = {name: words for name, words in DAY_INPUT_WORDS.items() if name != "day_high"} | {
    "day_low": "the session low"
}
NO_SHORT = "No short"


@dataclass
class Plan:
    symbol: str
    style: Literal["day", "trend", "dip", "discount"]
    kind: Literal["up", "down", "sideways", "buy_now", "buy_zone", "on_deck", "dip", "discount", "none"]
    status: Literal["ok", "skip", "wait", "no_plan", "no_buy"]
    order: Literal["market", "limit", "trigger", "close_above"] | None = None
    entry: float | None = None
    stop: float | None = None
    target: float | None = None  # day and dip plans
    risk_pct: float | None = None  # (entry - stop) / entry
    reward_risk: float | None = None  # day and dip plans
    headline: str = ""  # "Buy now, up to $351.61"
    line: str = ""  # the one-line plan shown on the Overview
    rule: str = ""  # the rule in words
    inputs: dict = field(default_factory=dict)  # the numbers the rule used
    for_next_session: bool = False
    ladder: list[dict] | None = None  # a discount plan's tranches: {"n", "below", "level", "now"}
    side: Literal["long", "short"] = "long"  # "short": sell short at the entry, the stop above it, the target below


def money(value: float) -> str:
    """Dollars as shown to the user: "$1,234.56", or "-$1,234.56" below zero."""
    text = f"${abs(value):,.2f}"
    return f"-{text}" if round(value, 2) < 0 else text


def _day_ranges(multiple: float) -> str:
    """A multiple of ATR14 in words, for the rule text."""
    words = {0.5: "half a typical day's range", 1.0: "one typical day's range"}
    return words.get(multiple, f"{multiple:g}× a typical day's range")


def _missing_rule(values: Mapping[str, float | None], words: Mapping[str, str]) -> str | None:
    """The no-plan rule naming the values that are missing or not finite (NaN, ±inf); None when all are numbers.

    NaN slips through comparisons and max/min unnoticed, so a plan never works from one.
    """
    missing = [words[name] for name, value in values.items() if value is None or not math.isfinite(value)]
    if not missing:
        return None
    names = missing[0] if len(missing) == 1 else f"{', '.join(missing[:-1])} and {missing[-1]}"
    verb = "is" if len(missing) == 1 else "are"
    return f"{names[0].upper()}{names[1:]} {verb} missing from the price data, so there is no valid plan."


def _no_plan(symbol: str, style: str, rule: str, inputs: dict, kind: str = "none", side: str = "long") -> Plan:
    """A plan with no levels: "No valid plan", and the rule saying why.

    Inputs that aren't finite are kept as None, so the snapshot stays strict JSON.
    """
    inputs = {name: None if isinstance(v, float) and not math.isfinite(v) else v for name, v in inputs.items()}
    return Plan(
        symbol, style, kind, "no_plan", headline=NO_VALID_PLAN, line=NO_VALID_PLAN, rule=rule, inputs=inputs,
        side=side,
    )


# --- Trend plans ----------------------------------------------------------------


def trend_plan(symbol: str, setup: str, *, price: float, ma50: float, ma200: float, atr: float, low_20d: float) -> Plan:
    """A9's trend plan for a ranked name: a buy for picks, a close-above trigger on deck, else no buy.

    No plan when any input is missing or not finite.
    """
    inputs = {"price": price, "ma50": ma50, "ma200": ma200, "atr": atr, "low_20d": low_20d}
    if rule := _missing_rule(inputs, TREND_INPUT_WORDS):
        return _no_plan(symbol, "trend", rule, inputs)
    if setup in PICK_SETUPS:
        return _pick_plan(symbol, inputs)
    trigger = ON_DECK_TRIGGER_FACTOR * ma200
    inputs["trigger"] = trigger
    if setup in ON_DECK_SETUPS:
        return _on_deck_plan(symbol, inputs)
    headline = f"No buy. Becomes a candidate above {money(trigger)}"
    rule = (
        f"{setup} is not a buy setup. It becomes a candidate above {money(trigger)}, "
        f"{ON_DECK_TRIGGER_FACTOR - 1:.0%} over its 200-day average ({money(ma200)})."
    )
    return Plan(symbol, "trend", "none", "no_buy", headline=headline, line=headline, rule=rule, inputs=inputs)


def _pick_plan(symbol: str, inputs: dict) -> Plan:
    """Uptrend or pullback: buy now when price is close to the 50-day, else wait for a pullback to it."""
    price, ma50, atr = inputs["price"], inputs["ma50"], inputs["atr"]
    cap = (1 + TREND_BUY_NOW_WITHIN) * ma50
    stop_rule = (
        f"Stop a little under the 50-day: the lower of the 50-day minus {_day_ranges(TREND_STOP_BELOW_MA50_ATR)} "
        f"and the entry minus {_day_ranges(TREND_STOP_MIN_ATR)} ({money(atr)})."
    )
    if price <= cap:
        kind, order, entry = "buy_now", "market", float(price)
        headline = f"Buy now, up to {money(cap)}"
        where = f"within {TREND_BUY_NOW_WITHIN:.0%} of" if price > ma50 else "at or below"
        rule = f"Price is {where} its 50-day average ({money(ma50)}), so buy now, up to {money(cap)}. {stop_rule}"
        inputs["cap"] = cap
    else:
        kind, order, entry = "buy_zone", "limit", float(ma50)
        headline = f"Buy zone: pullback to the 50-day {money(ma50)}"
        rule = (
            f"Price is more than {TREND_BUY_NOW_WITHIN:.0%} above its 50-day average ({money(ma50)}), "
            f"so wait for a pullback to it. {stop_rule}"
        )
    stop = float(min(ma50 - TREND_STOP_BELOW_MA50_ATR * atr, entry - TREND_STOP_MIN_ATR * atr))
    risk = (entry - stop) / entry
    return Plan(
        symbol,
        "trend",
        kind,
        "ok",
        order=order,
        entry=entry,
        stop=stop,
        risk_pct=risk,
        headline=headline,
        line=f"{headline} · stop {money(stop)} · risk {risk:.1%}",
        rule=rule,
        inputs=inputs,
    )


def _on_deck_plan(symbol: str, inputs: dict) -> Plan:
    """Near the 200-day or turning up: buy only on a close above the trigger; wait when the stop is too far."""
    trigger, atr, low_20d = inputs["trigger"], inputs["atr"], inputs["low_20d"]
    stop = float(trigger - max(TREND_STOP_MIN_ATR * atr, trigger - low_20d))
    risk = (trigger - stop) / trigger
    rule = (
        f"Buy only on a close above {money(trigger)}, {ON_DECK_TRIGGER_FACTOR - 1:.0%} over the 200-day average "
        f"({money(inputs['ma200'])}), with a stop at the lower of the trigger minus {_day_ranges(TREND_STOP_MIN_ATR)} "
        f"({money(atr)}) and the {ON_DECK_LOW_DAYS}-day low ({money(low_20d)})."
    )
    if risk > ON_DECK_MAX_RISK + _EPS:
        status, headline = "wait", TOO_WIDE
        line = f"{TOO_WIDE} ({risk:.1%}) · buy only on a close above {money(trigger)}"
        rule += f" That risks {risk:.1%}, more than {ON_DECK_MAX_RISK:.0%}, so wait."
    else:
        status, headline = "ok", f"Buy only on a close above {money(trigger)}"
        line = f"{headline} · stop {money(stop)} · risk {risk:.1%}"
        rule += f" That risks {risk:.1%}, within the {ON_DECK_MAX_RISK:.0%} limit."
    return Plan(
        symbol,
        "trend",
        "on_deck",
        status,
        order="close_above",
        entry=float(trigger),
        stop=stop,
        risk_pct=risk,
        headline=headline,
        line=line,
        rule=rule,
        inputs=inputs,
    )


# --- Trend shorts ----------------------------------------------------------------


def trend_short_plan(symbol: str, setup: str, *, price: float, ma50: float, atr: float, low_20d: float) -> Plan:
    """The trend short for a ranked name in a Downtrend or Breaking down, below its 50-day average.

    Within SHORT_RALLY_ATR typical day's ranges under the 50-day: sell short on a rally up to it (a limit at the
    50-day), the stop SHORT_STOP_ATR ranges above it. Further down: sell short on a break below the 20-day low (a
    trigger at the low × SHORT_BREAK_FACTOR), the stop one range above the entry. The target is SHORT_TARGET_R times
    the risk below the entry, where the shorts are covered. A plan risking more than SHORT_MAX_RISK waits. Any other
    setup, or a price at or above the 50-day, has no short. No plan when an input is missing.
    """
    inputs = {"price": price, "ma50": ma50, "atr": atr, "low_20d": low_20d}
    if rule := _missing_rule(inputs, SHORT_INPUT_WORDS):
        return _no_plan(symbol, "trend", rule, inputs, side="short")
    inputs = {name: float(value) for name, value in inputs.items()}
    if setup not in SHORT_SETUPS or not price < ma50:
        where = f"{setup}" if setup not in SHORT_SETUPS else f"at or above its 50-day average ({money(ma50)})"
        rule = (
            f"Shorts are for Downtrend and Breaking-down names under their 50-day average; this one is {where}, "
            "so there is no short."
        )
        return Plan(symbol, "trend", "none", "no_buy", headline=NO_SHORT, line=NO_SHORT, rule=rule, inputs=inputs,
                    side="short")
    if ma50 - price <= SHORT_RALLY_ATR * atr + _EPS:
        kind, order, entry = "short_rally", "limit", float(ma50)
        stop = float(ma50 + SHORT_STOP_ATR * atr)
        headline = f"Short a rally to {money(entry)}"
        how = (
            f"{setup}, {money(ma50 - price)} under its 50-day average ({money(ma50)}), within "
            f"{_day_ranges(SHORT_RALLY_ATR)} ({money(atr)}), so sell short on a rally up to it. Stop at "
            f"{money(stop)}, {_day_ranges(SHORT_STOP_ATR)} above the 50-day."
        )
    else:
        kind, order, entry = "short_break", "trigger", float(low_20d * SHORT_BREAK_FACTOR)
        stop = float(entry + atr)
        headline = f"Short below {money(entry)}"
        how = (
            f"{setup}, more than {_day_ranges(SHORT_RALLY_ATR)} under its 50-day average ({money(ma50)}), so sell "
            f"short on a break below the {ON_DECK_LOW_DAYS}-day low ({money(low_20d)}) at {money(entry)}. Stop at "
            f"{money(stop)}, one typical day's range ({money(atr)}) above the entry."
        )
    target = float(entry - SHORT_TARGET_R * (stop - entry))
    risk = (stop - entry) / entry
    how += f" Cover at {money(target)}, {SHORT_TARGET_R:g}× the risk below the entry."
    if target <= 0:
        return _no_plan(symbol, "trend", f"The target ({money(target)}) would be at or under zero.", inputs, kind,
                        side="short")
    if risk > SHORT_MAX_RISK + _EPS:
        status, line = "wait", f"{TOO_WIDE} ({risk:.1%}) · {headline.lower()}"
        how += f" That risks {risk:.1%}, more than {SHORT_MAX_RISK:.0%}, so wait."
        headline = TOO_WIDE
    else:
        status, line = "ok", f"{headline} · stop {money(stop)} · cover at {money(target)}"
        how += f" That risks {risk:.1%}."
    return Plan(
        symbol, "trend", kind, status, order=order, entry=entry, stop=stop, target=target, risk_pct=risk,
        reward_risk=SHORT_TARGET_R, headline=headline, line=line, rule=how, inputs=inputs, side="short",
    )


# --- Day plans ------------------------------------------------------------------


def regular_bars(intraday: pd.DataFrame, session: date) -> pd.DataFrame:
    """That date's regular-session bars: from 9:30 AM ET to its close (4:00 PM, or 1:00 PM on an early close)."""
    stamps = intraday.index.tz_convert(ET)
    keep = (stamps.date == session) & (stamps.time >= REGULAR_OPEN) & (stamps.time < regular_close(session))
    return intraday[keep]


def vwap(bars: pd.DataFrame) -> float | None:
    """Volume-weighted average price over the bars that traded; None when none did.

    Each bar counts at its typical price (high + low + close) / 3 when the frame has highs and lows, else its close.
    """
    if {"high", "low"} <= set(bars.columns):
        price = (bars["high"] + bars["low"] + bars["close"]) / 3
    else:
        price = bars["close"]
    traded = (bars["volume"] > 0) & price.notna()
    if not traded.any():
        return None
    volume = bars["volume"][traded]
    return float((price[traded] * volume).sum() / volume.sum())


def slope_per_hour(closes: pd.Series) -> float:
    """Least-squares slope of the closes against hours since the first bar, over their mean: 0.006 is +0.6%/h.

    0 with fewer than two closes.
    """
    if len(closes) < 2:
        return 0.0
    hours = [(stamp - closes.index[0]).total_seconds() / 3600 for stamp in closes.index]
    values = [float(close) for close in closes]
    return linear_regression(hours, values).slope / fmean(values)


def day_levels(
    symbol: str,
    *,
    price: float,
    vwap: float,
    slope: float,
    window_low: float,
    window_high: float,
    avg_abs_change: float,
    atr: float,
    prev_close: float,
    day_high: float,
) -> Plan:
    """A9's day-trade case table, target and reward:risk check, from numbers already worked out.

    No plan when any of them is missing or not finite.
    """
    inputs = {
        "vwap": vwap,
        "slope": slope,
        "window_low": window_low,
        "window_high": window_high,
        "avg_abs_change": avg_abs_change,
        "atr": atr,
        "prev_close": prev_close,
        "day_high": day_high,
    }
    if rule := _missing_rule({"price": price} | inputs, DAY_INPUT_WORDS):
        return _no_plan(symbol, "day", rule, inputs)
    if slope > PLAN_SLOPE_PER_HOUR and price > vwap:
        kind, order = "up", "limit"
        entry = float(max(vwap, window_low))
        stop = float(min(vwap, window_low) - PLAN_UP_STOP_CHANGE_FRACTION * avg_abs_change)
        headline = f"Pullback buy at {money(entry)}"
        rule = (
            f"Rising {slope:.1%} an hour and above VWAP ({money(vwap)}), so buy a pullback to {money(entry)}, the "
            f"higher of VWAP and the recent low ({money(window_low)}). Stop at {money(stop)}, "
            f"{PLAN_UP_STOP_CHANGE_FRACTION:g}× the average 5-minute move ({money(avg_abs_change)}) under the lower "
            "of the two"
        )
    elif slope < -PLAN_SLOPE_PER_HOUR and price < vwap:
        kind, order = "down", "trigger"
        entry = float(vwap)
        stop = float(entry - PLAN_DOWN_STOP_ATR * atr)
        headline = f"No buy yet: buy only if it climbs back above VWAP {money(entry)}"
        rule = (
            f"Falling {-slope:.1%} an hour and below VWAP, so buy only if it climbs back above VWAP ({money(entry)}). "
            f"Stop at {money(stop)}, {_day_ranges(PLAN_DOWN_STOP_ATR)} ({money(atr)}) under it"
        )
    else:
        kind, order = "sideways", "trigger"
        entry = float(window_high * PLAN_BREAKOUT_FACTOR)
        stop = float(window_low)
        headline = f"Breakout buy above {money(entry)}"
        rule = (
            f"No clear trend against VWAP (slope {slope:+.1%} an hour, VWAP {money(vwap)}), so buy a breakout at "
            f"{money(entry)}, {PLAN_BREAKOUT_FACTOR - 1:.1%} above the recent high ({money(window_high)}). "
            f"Stop at the recent low ({money(stop)})"
        )
    if stop >= entry:
        rule = f"The stop ({money(stop)}) would not be below the entry ({money(entry)}), so there is no valid plan."
        return _no_plan(symbol, "day", rule, inputs, kind)
    levels = {"VWAP": vwap, "the previous close": prev_close, "the session high": day_high}
    target, target_rule = _day_target(entry, stop, levels)
    reward_risk = (target - entry) / (entry - stop)
    if reward_risk < PLAN_MIN_REWARD_RISK - _EPS:
        status, headline, line = "skip", POOR_REWARD, f"{POOR_REWARD} ({reward_risk:.2f})"
        why = f" Reward:risk is {reward_risk:.2f}, under the {PLAN_MIN_REWARD_RISK:g} minimum, so skip."
    else:
        status, line, why = "ok", f"{headline} · stop {money(stop)} · target {money(target)}", ""
    return Plan(
        symbol,
        "day",
        kind,
        status,
        order=order,
        entry=entry,
        stop=stop,
        target=target,
        risk_pct=(entry - stop) / entry,
        reward_risk=reward_risk,
        headline=headline,
        line=line,
        rule=f"{rule}; {target_rule}.{why}",
        inputs=inputs,
    )


def _day_target(entry: float, stop: float, levels: Mapping[str, float]) -> tuple[float, str]:
    """The nearest named level strictly above the entry, else PLAN_FALLBACK_TARGET_R times the risk above it."""
    above = {name: float(level) for name, level in levels.items() if level > entry}
    if above:
        name = min(above, key=above.get)
        return above[name], f"target the nearest level above the entry, {name} ({money(above[name])})"
    target = entry + PLAN_FALLBACK_TARGET_R * (entry - stop)
    words = f"nothing sits above the entry, so target {PLAN_FALLBACK_TARGET_R:g}× the risk above it ({money(target)})"
    return target, words


def day_short_levels(
    symbol: str,
    *,
    price: float,
    vwap: float,
    slope: float,
    window_low: float,
    window_high: float,
    avg_abs_change: float,
    atr: float,
    prev_close: float,
    day_low: float,
) -> Plan:
    """The day short, the mirror of the day plans' table. Falling and below VWAP: sell short a failed retest of VWAP
    (a limit at the lower of VWAP and the recent high), the stop a quarter of the average 5-minute move above the
    higher of the two. Rising and above VWAP: no short. Otherwise (flat): sell short a breakdown below the 2-hour low
    (a trigger), the stop at the recent high. The target is the nearest level below the entry (VWAP, the previous
    close, the session low), else PLAN_FALLBACK_TARGET_R times the risk; under PLAN_MIN_REWARD_RISK it is a skip."""
    inputs = {
        "vwap": vwap, "slope": slope, "window_low": window_low, "window_high": window_high,
        "avg_abs_change": avg_abs_change, "atr": atr, "prev_close": prev_close, "day_low": day_low,
    }
    if rule := _missing_rule({"price": price} | inputs, DAY_SHORT_INPUT_WORDS):
        return _no_plan(symbol, "day", rule, inputs, side="short")
    if slope > PLAN_SLOPE_PER_HOUR and price > vwap:
        rule = f"Rising {slope:.1%} an hour and above VWAP ({money(vwap)}), so no short."
        return Plan(symbol, "day", "none", "no_buy", headline=NO_SHORT, line=NO_SHORT, rule=rule, inputs=inputs,
                    side="short")
    if slope < -PLAN_SLOPE_PER_HOUR and price < vwap:
        kind, order = "short_vwap", "limit"
        entry = float(min(vwap, window_high))
        stop = float(max(vwap, window_high) + PLAN_UP_STOP_CHANGE_FRACTION * avg_abs_change)
        headline = f"Short a failed retest at {money(entry)}"
        rule = (
            f"Falling {-slope:.1%} an hour and below VWAP ({money(vwap)}), so sell short a failed retest at "
            f"{money(entry)}, the lower of VWAP and the recent high ({money(window_high)}). Stop at {money(stop)}, "
            f"{PLAN_UP_STOP_CHANGE_FRACTION:g}× the average 5-minute move ({money(avg_abs_change)}) above the higher "
            "of the two"
        )
    else:
        kind, order = "short_break", "trigger"
        entry = float(window_low * (2 - PLAN_BREAKOUT_FACTOR))
        stop = float(window_high)
        headline = f"Short below {money(entry)}"
        rule = (
            f"No clear trend against VWAP (slope {slope:+.1%} an hour, VWAP {money(vwap)}), so sell short a breakdown "
            f"at {money(entry)}, {PLAN_BREAKOUT_FACTOR - 1:.1%} below the recent low ({money(window_low)}). Stop at "
            f"the recent high ({money(stop)})"
        )
    if stop <= entry:
        rule = f"The stop ({money(stop)}) would not be above the entry ({money(entry)}), so there is no valid plan."
        return _no_plan(symbol, "day", rule, inputs, kind, side="short")
    levels = {"VWAP": vwap, "the previous close": prev_close, "the session low": day_low}
    below = {name: float(level) for name, level in levels.items() if level < entry}
    if below:
        name = max(below, key=below.get)
        target, target_rule = below[name], f"cover at the nearest level below the entry, {name} ({money(below[name])})"
    else:
        target = entry - PLAN_FALLBACK_TARGET_R * (stop - entry)
        target_rule = (
            f"nothing sits below the entry, so cover at {PLAN_FALLBACK_TARGET_R:g}× the risk below it ({money(target)})"
        )
    reward_risk = (entry - target) / (stop - entry)
    if reward_risk < PLAN_MIN_REWARD_RISK - _EPS:
        status, headline, line = "skip", POOR_REWARD, f"{POOR_REWARD} ({reward_risk:.2f})"
        why = f" Reward:risk is {reward_risk:.2f}, under the {PLAN_MIN_REWARD_RISK:g} minimum, so skip."
    else:
        status, line, why = "ok", f"{headline} · stop {money(stop)} · cover at {money(target)}", ""
    return Plan(
        symbol, "day", kind, status, order=order, entry=entry, stop=stop, target=target,
        risk_pct=(stop - entry) / entry, reward_risk=reward_risk, headline=headline, line=line,
        rule=f"{rule}; {target_rule}.{why}", inputs=inputs, side="short",
    )


def _latest_session(intraday: pd.DataFrame) -> tuple[date, pd.DataFrame] | None:
    """The latest date that has regular-session bars, with those bars."""
    for session in sorted(set(intraday.index.tz_convert(ET).date), reverse=True):
        bars = regular_bars(intraday, session).dropna(subset=["close"])
        if not bars.empty:
            return session, bars
    return None


def day_plan(
    symbol: str, intraday: pd.DataFrame, daily: pd.DataFrame, price: float, atr: float, now: datetime,
    short: bool = False,
) -> Plan:
    """A9's day-trade plan from the latest session with regular-session bars at or before `now`; with `short`, the
    day short (day_short_levels) from the same bars.

    The window is that session's bars stamped in (latest bar - PLAN_WINDOW_MINUTES, latest bar], so two hours
    of 5-minute bars is 24 (fewer after a later open). Unless `now` is in that session's regular hours, the plan
    is for the next session.
    """
    found = None if intraday.empty else _latest_session(intraday[intraday.index <= now])
    if found is None:
        session = None
        plan = _no_plan(symbol, "day", "There are no regular-session 5-minute bars yet, so there is no plan.", {},
                        side="short" if short else "long")
    else:
        session, bars = found
        plan = _session_plan(symbol, session, bars, daily, price, atr, short)
    plan.for_next_session = not (session_at(now) == "regular" and now.astimezone(ET).date() == session)
    return plan


def _session_plan(
    symbol: str, session: date, bars: pd.DataFrame, daily: pd.DataFrame, price: float, atr: float, short: bool = False
) -> Plan:
    """The plan from one session's regular bars, or no plan when they can't support one."""
    window = bars[bars.index > bars.index[-1] - timedelta(minutes=PLAN_WINDOW_MINUTES)]
    inputs = {"window_bars": len(window), "session": session.isoformat()}
    session_vwap = vwap(bars)
    earlier_closes = daily["close"][daily.index.date < session].dropna()
    side = "short" if short else "long"
    if len(window) < PLAN_MIN_BARS:
        rule = f"A plan needs {PLAN_MIN_BARS} regular-session 5-minute bars and there are {len(window)}."
        return _no_plan(symbol, "day", rule, inputs, side=side)
    if session_vwap is None:
        return _no_plan(symbol, "day", "No regular-session volume to work out VWAP from, so there is no plan.", inputs,
                        side=side)
    if earlier_closes.empty:
        return _no_plan(symbol, "day", "There is no previous close to plan from.", inputs, side=side)
    common = dict(
        price=price,
        vwap=session_vwap,
        slope=slope_per_hour(window["close"]),
        window_low=float(window["low"].min()),
        window_high=float(window["high"].max()),
        avg_abs_change=float(window["close"].diff().abs().mean()),
        atr=atr,
        prev_close=float(earlier_closes.iloc[-1]),
    )
    if short:
        plan = day_short_levels(symbol, **common, day_low=float(bars["low"].min()))
    else:
        plan = day_levels(symbol, **common, day_high=float(bars["high"].max()))
    plan.inputs |= inputs
    return plan


# --- Dip plans (A21) ------------------------------------------------------------


def dip_plan(
    symbol: str, *, day_high: float, low_10d: float, atr: float, ma20: float, drop_high: float | None = None
) -> Plan:
    """The dip (rebound) plan: a trigger just above today's high, a stop under the 10-day low, and a target
    DIP_RETRACE of the fall back up, from the 10-day low to `drop_high` where the fall started (the 20-day average
    when there is no such high).

    No plan when any input is missing or not finite; a skip when the target leaves too little reward for the risk.
    """
    inputs = {"day_high": day_high, "low_10d": low_10d, "atr": atr, "ma20": ma20}
    if rule := _missing_rule(inputs, DIP_INPUT_WORDS):
        return _no_plan(symbol, "dip", rule, inputs | {"time_stop_days": DIP_TIME_STOP_DAYS})
    inputs = {name: float(value) for name, value in inputs.items()} | {"time_stop_days": DIP_TIME_STOP_DAYS}
    entry = day_high * DIP_ENTRY_FACTOR
    stop = low_10d - DIP_STOP_ATR * atr
    if drop_high is not None and math.isfinite(drop_high) and drop_high > low_10d:
        inputs["drop_high"] = float(drop_high)
        target = float(low_10d + DIP_RETRACE * (drop_high - low_10d))
        target_words = (
            f"Target {money(target)}, {DIP_RETRACE:.0%} of the fall back up from the {DIP_LOW_DAYS}-day low "
            f"({money(low_10d)}) to where it started ({money(drop_high)})."
        )
        room = f"Skip: no room up to {money(target)}"
    else:
        target = float(ma20)
        target_words = f"Target the {DIP_MA_DAYS}-day average ({money(target)}), the usual snap-back level."
        room = f"Skip: no room up to the {DIP_MA_DAYS}-day ({money(target)})"
    if stop >= entry:
        rule = f"The stop ({money(stop)}) would not be below the entry ({money(entry)}), so there is no valid plan."
        return _no_plan(symbol, "dip", rule, inputs, "dip")
    headline = f"Dip buy above {money(entry)}"
    rule = (
        f"Buy on a move above {money(entry)}, today's high ({money(day_high)}) × {DIP_ENTRY_FACTOR:g}, as confirmation "
        f"of the bounce. Stop at {money(stop)}, the {DIP_LOW_DAYS}-day low ({money(low_10d)}) less "
        f"{_day_ranges(DIP_STOP_ATR)} ({money(atr)}). {target_words} Sell at the close after {DIP_TIME_STOP_DAYS} "
        "trading days if neither the stop nor the target has hit."
    )
    reward_risk = (target - entry) / (entry - stop)
    if target <= entry:
        status, headline, line = "skip", POOR_REWARD, room
        rule += " The target is not above the entry, so there is no room: skip."
    elif reward_risk < DIP_MIN_REWARD_RISK - _EPS:
        status, headline, line = "skip", POOR_REWARD, f"{POOR_REWARD} ({reward_risk:.2f})"
        rule += f" Reward:risk is {reward_risk:.2f}, under the {DIP_MIN_REWARD_RISK:g} minimum, so skip."
    else:
        status, line = "ok", f"{headline} · stop {money(stop)} · target {money(target)}"
    return Plan(
        symbol,
        "dip",
        "dip",
        status,
        order="trigger",
        entry=entry,
        stop=stop,
        target=target,
        risk_pct=(entry - stop) / entry,
        reward_risk=reward_risk,
        headline=headline,
        line=line,
        rule=rule,
        inputs=inputs,
    )


# --- Discount ladders -----------------------------------------------------------


def _part(best: Mapping | None, key: str) -> float | None:
    """A Best buys part's 0-100 score; None when it has none."""
    for part in (best or {}).get("components") or []:
        if part.get("key") == key:
            score = part.get("score")
            ok = isinstance(score, int | float) and not isinstance(score, bool) and math.isfinite(score)
            return float(score) if ok else None
    return None


def discount_quality(kind: str, best: Mapping | None, fundamentals: Mapping | None) -> tuple[bool, str]:
    """The discount ladder's quality gate, from what Best buys already worked out: (passes, the reason in words).

    A stock needs a Quality part of DISCOUNT_MIN_QUALITY or more, a positive profit margin when Yahoo gives one,
    and (when analysts cover it) an Analysts part of DISCOUNT_MIN_ANALYSTS or more. An ETF has no fundamentals, so
    it needs a Best buys total of DISCOUNT_ETF_MIN_BEST or more.
    """
    if kind != "stock":
        total = (best or {}).get("total")
        if isinstance(total, bool) or not isinstance(total, int | float) or not math.isfinite(total):
            return False, "there is no Best buys score to judge it by"
        ok = total >= DISCOUNT_ETF_MIN_BEST - _EPS
        return ok, f"as an ETF with no fundamentals, its Best buys score is {total:.0f} ({'≥' if ok else '<'} " \
                   f"{DISCOUNT_ETF_MIN_BEST})"
    quality, analysts = _part(best, "quality"), _part(best, "analysts")
    margin = (fundamentals or {}).get("profit_margin")
    problems, good = [], []
    if quality is None:
        problems.append("there is no quality data")
    elif quality < DISCOUNT_MIN_QUALITY - _EPS:
        problems.append(f"quality is {quality:.0f}, under {DISCOUNT_MIN_QUALITY}")
    else:
        good.append(f"quality {quality:.0f}")
    if isinstance(margin, int | float) and not isinstance(margin, bool) and math.isfinite(margin):
        if margin <= 0:
            problems.append(f"it loses money (profit margin {margin:.0%})")
        else:
            good.append(f"profit margin {margin:.0%}")
    if analysts is not None:
        if analysts < DISCOUNT_MIN_ANALYSTS - _EPS:
            problems.append(f"analysts score {analysts:.0f}, under {DISCOUNT_MIN_ANALYSTS}")
        else:
            good.append(f"analysts {analysts:.0f}")
    if problems:
        return False, " and ".join(problems)
    return True, ", ".join(good)


def _upper(text: str) -> str:
    return text[:1].upper() + text[1:]


def discount_plan(
    symbol: str,
    *,
    price: float,
    high_52w: float,
    atr: float,
    quality: tuple[bool, str] = (True, "quality not checked"),
    high_all: float | None = None,
) -> Plan:
    """A discount ladder: three equal tranches at DISCOUNT_LEVELS under the 52-week high. A tranche whose level is
    at or above the price is buyable now (at market); the rest wait as limits at their levels. One stop for all of
    them, DISCOUNT_STOP under the planned average cost (the levels, with the price for those already passed). Sell
    DISCOUNT_PART_SOLD at DISCOUNT_TAKE_PART_AT of the way from that average back to the high, then the stop rises
    to the entry and the rest trails DISCOUNT_TRAIL_ATR ATRs under the highest close.

    "No buy" when the price is less than the first level under the high, deeper than DISCOUNT_MAX_DEPTH (a falling
    knife), or when `quality` (discount_quality) fails; no plan when an input is missing.
    """
    inputs = {"price": price, "high_52w": high_52w, "atr": atr}
    if rule := _missing_rule(inputs, DISCOUNT_INPUT_WORDS):
        return _no_plan(symbol, "discount", rule, inputs)
    inputs = {name: float(value) for name, value in inputs.items()}
    if high_all is not None and math.isfinite(high_all):
        inputs["high_all"] = float(high_all)
    depth = 1 - price / high_52w
    inputs |= {"depth": depth, "time_stop_days": DISCOUNT_TIME_STOP_DAYS}
    ladder = [
        {"n": n, "below": below, "level": float((1 - below) * high_52w), "now": bool((1 - below) * high_52w >= price)}
        for n, below in enumerate(DISCOUNT_LEVELS, start=1)
    ]
    first = ladder[0]["level"]
    off = f"{depth:.0%} under its 52-week high ({money(high_52w)})"
    quality_ok, quality_words = quality
    if depth < DISCOUNT_LEVELS[0] - _EPS:
        headline = f"No discount yet: first buy at {money(first)}"
        rule = (
            f"Only {max(depth, 0.0):.0%} under its 52-week high ({money(high_52w)}). A discount ladder starts "
            f"{DISCOUNT_LEVELS[0]:.0%} under it, at {money(first)}."
        )
        return _discount_no_buy(symbol, headline, rule, inputs, ladder)
    if depth > DISCOUNT_MAX_DEPTH + _EPS:
        headline = f"No buy: {depth:.0%} under its high, a falling knife"
        rule = (
            f"{_upper(off)}: deeper than {DISCOUNT_MAX_DEPTH:.0%} is treated as a falling knife, so no discount ladder. "
            f"It becomes a candidate again back above {money((1 - DISCOUNT_MAX_DEPTH) * high_52w)}."
        )
        return _discount_no_buy(symbol, headline, rule, inputs, ladder)
    if not quality_ok:
        headline = "No discount buy: fails the quality check"
        rule = f"{_upper(off)}, but {quality_words}, so no discount ladder."
        return _discount_no_buy(symbol, headline, rule, inputs, ladder)

    average = sum(min(t["level"], price) for t in ladder) / len(ladder)
    stop = float((1 - DISCOUNT_STOP) * average)
    target = float(average + DISCOUNT_TAKE_PART_AT * (high_52w - average))
    now = [t for t in ladder if t["now"]]
    later = [t for t in ladder if not t["now"]]
    if not later:
        headline = f"Discount buy: all {len(ladder)} tranches now"
        buyable = f"all three are above the price ({money(price)}), so buyable now"
    elif len(now) == 1:
        headline = f"Discount buy: 1st tranche now, more at {' and '.join(money(t['level']) for t in later)}"
        buyable = f"the first is above the price ({money(price)}), so buyable now"
    else:
        headline = f"Discount buy: {len(now)} tranches now, the last at {money(later[0]['level'])}"
        buyable = f"{len(now)} are above the price ({money(price)}), so buyable now"
    levels = ", ".join(f"{money(t['level'])} ({t['below']:.0%} under)" for t in ladder)
    inputs |= {"average": average, "quality": quality_words}
    rule = (
        f"{_upper(off)}, and {quality_words}. Buy in three equal tranches at {levels}; {buyable}. One stop for all of "
        f"them at {money(stop)}, {DISCOUNT_STOP:.0%} under the planned average cost ({money(average)}). Sell "
        f"{DISCOUNT_PART_SOLD:.0%} at {money(target)}, {DISCOUNT_TAKE_PART_AT:.0%} of the way back to the high; then "
        f"the stop rises to the entry and the rest trails {DISCOUNT_TRAIL_ATR:g} typical day's ranges ({money(atr)}) "
        f"under the highest close. Sold after {DISCOUNT_TIME_STOP_DAYS} trading days at the latest."
    )
    if high_all is not None and math.isfinite(high_all) and high_all > high_52w * (1 + 1e-6):
        rule += f" Its highest price in the history held is {money(high_all)}."
    return Plan(
        symbol,
        "discount",
        "discount",
        "ok",
        order="market",
        entry=float(price),
        stop=stop,
        target=target,
        risk_pct=(average - stop) / average,
        reward_risk=(target - average) / (average - stop),
        headline=headline,
        line=f"{headline} · stop {money(stop)} · sell half at {money(target)}",
        rule=rule,
        inputs=inputs,
        ladder=ladder,
    )


def _discount_no_buy(symbol: str, headline: str, rule: str, inputs: dict, ladder: list[dict]) -> Plan:
    return Plan(
        symbol, "discount", "discount", "no_buy", headline=headline, line=headline, rule=rule, inputs=inputs,
        ladder=ladder,
    )


# --- The plan that fits best ----------------------------------------------------

PLAN_STYLES = ("trend", "dip", "discount", "short")  # choose_plan's order of preference among plans that are "ok"


def choose_plan(plans: Mapping[str, Plan | None]) -> dict:
    """The plan that fits a ranked name best, from its plans by style ("trend", "dip", "discount", "short" for the
    trend short), and the others worth listing beside it.

    An "ok" plan wins, in PLAN_STYLES order: a trend buy (uptrend, pullback or on-deck trigger), then a dip
    (rebound) buy, then a discount ladder, then the trend short (a Downtrend or Breaking-down name no buy fits).
    With none, the trend plan stands: its "No buy" or "Wait" says what would change it. Alternates are the other
    plans that are "ok" or "wait", so a name with both a buy and a short lists both. Returns {"style",
    "alternates"}; style is None when there is no plan at all.
    """
    present = {style: plan for style, plan in plans.items() if plan is not None}
    ok = [style for style in PLAN_STYLES if style in present and present[style].status == "ok"]
    style = ok[0] if ok else next((s for s in PLAN_STYLES if s in present), None)
    alternates = [s for s in PLAN_STYLES if s != style and s in present and present[s].status in ("ok", "wait")]
    return {"style": style, "alternates": alternates}


# --- Actionable day picks (A10) -------------------------------------------------


def is_actionable(day: DayResult, plan: Plan | None) -> bool:
    """In play, with a valid plan that isn't a skip, whose buy level is within reach today."""
    return (
        day.passes_gate
        and plan is not None
        and plan.status == "ok"
        and abs(plan.entry - day.price) <= PLAN_REACHABLE_ATR * day.atr
    )


def actionable_picks(day: Iterable[DayResult], plans: Mapping[str, Plan]) -> list[str]:
    """The Overview's day picks: the top DAY_PICKS actionable names by in-play score."""
    return [r.symbol for r in day_picks(r for r in day if is_actionable(r, plans.get(r.symbol)))]


def day_badge(day: DayResult, plan: Plan | None, picks: Collection[str]) -> str:
    """The Day trade tab's badge: "Quiet", "Pick", "Skip" or "In play"."""
    if not day.passes_gate:
        return "Quiet"
    if day.symbol in picks:
        return "Pick"
    if plan is None or plan.status != "ok":
        return "Skip"
    return "In play"
