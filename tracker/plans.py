"""Rule-based trade plans (A9, dips A21) and which day trades are actionable picks (A10). Pure functions."""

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
    DIP_STOP_ATR,
    DIP_TIME_STOP_DAYS,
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
    TREND_BUY_NOW_WITHIN,
    TREND_STOP_BELOW_MA50_ATR,
    TREND_STOP_MIN_ATR,
)
from tracker.market import ET, REGULAR_OPEN, regular_close, session_at
from tracker.scoring import DayResult, day_picks
from tracker.setups import ON_DECK_SETUPS, PICK_SETUPS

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


@dataclass
class Plan:
    symbol: str
    style: Literal["day", "trend", "dip"]
    kind: Literal["up", "down", "sideways", "buy_now", "buy_zone", "on_deck", "dip", "none"]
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


def _no_plan(symbol: str, style: str, rule: str, inputs: dict, kind: str = "none") -> Plan:
    """A plan with no levels: "No valid plan", and the rule saying why.

    Inputs that aren't finite are kept as None, so the snapshot stays strict JSON.
    """
    inputs = {name: None if isinstance(v, float) and not math.isfinite(v) else v for name, v in inputs.items()}
    return Plan(symbol, style, kind, "no_plan", headline=NO_VALID_PLAN, line=NO_VALID_PLAN, rule=rule, inputs=inputs)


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


def _latest_session(intraday: pd.DataFrame) -> tuple[date, pd.DataFrame] | None:
    """The latest date that has regular-session bars, with those bars."""
    for session in sorted(set(intraday.index.tz_convert(ET).date), reverse=True):
        bars = regular_bars(intraday, session).dropna(subset=["close"])
        if not bars.empty:
            return session, bars
    return None


def day_plan(symbol: str, intraday: pd.DataFrame, daily: pd.DataFrame, price: float, atr: float, now: datetime) -> Plan:
    """A9's day-trade plan from the latest session with regular-session bars at or before `now`.

    The window is that session's bars stamped in (latest bar - PLAN_WINDOW_MINUTES, latest bar], so two hours
    of 5-minute bars is 24 (fewer after a later open). Unless `now` is in that session's regular hours, the plan
    is for the next session.
    """
    found = None if intraday.empty else _latest_session(intraday[intraday.index <= now])
    if found is None:
        session = None
        plan = _no_plan(symbol, "day", "There are no regular-session 5-minute bars yet, so there is no plan.", {})
    else:
        session, bars = found
        plan = _session_plan(symbol, session, bars, daily, price, atr)
    plan.for_next_session = not (session_at(now) == "regular" and now.astimezone(ET).date() == session)
    return plan


def _session_plan(
    symbol: str, session: date, bars: pd.DataFrame, daily: pd.DataFrame, price: float, atr: float
) -> Plan:
    """The plan from one session's regular bars, or no plan when they can't support one."""
    window = bars[bars.index > bars.index[-1] - timedelta(minutes=PLAN_WINDOW_MINUTES)]
    inputs = {"window_bars": len(window), "session": session.isoformat()}
    session_vwap = vwap(bars)
    earlier_closes = daily["close"][daily.index.date < session].dropna()
    if len(window) < PLAN_MIN_BARS:
        rule = f"A plan needs {PLAN_MIN_BARS} regular-session 5-minute bars and there are {len(window)}."
        return _no_plan(symbol, "day", rule, inputs)
    if session_vwap is None:
        return _no_plan(symbol, "day", "No regular-session volume to work out VWAP from, so there is no plan.", inputs)
    if earlier_closes.empty:
        return _no_plan(symbol, "day", "There is no previous close to plan from.", inputs)
    plan = day_levels(
        symbol,
        price=price,
        vwap=session_vwap,
        slope=slope_per_hour(window["close"]),
        window_low=float(window["low"].min()),
        window_high=float(window["high"].max()),
        avg_abs_change=float(window["close"].diff().abs().mean()),
        atr=atr,
        prev_close=float(earlier_closes.iloc[-1]),
        day_high=float(bars["high"].max()),
    )
    plan.inputs |= inputs
    return plan


# --- Dip plans (A21) ------------------------------------------------------------


def dip_plan(symbol: str, *, day_high: float, low_10d: float, atr: float, ma20: float) -> Plan:
    """A21's dip-buy plan: a trigger just above today's high, a stop under the 10-day low, the 20-day as target.

    No plan when any input is missing or not finite; a skip when the 20-day leaves too little reward for the risk.
    """
    inputs = {"day_high": day_high, "low_10d": low_10d, "atr": atr, "ma20": ma20}
    if rule := _missing_rule(inputs, DIP_INPUT_WORDS):
        return _no_plan(symbol, "dip", rule, inputs | {"time_stop_days": DIP_TIME_STOP_DAYS})
    inputs = {name: float(value) for name, value in inputs.items()} | {"time_stop_days": DIP_TIME_STOP_DAYS}
    entry = day_high * DIP_ENTRY_FACTOR
    stop = low_10d - DIP_STOP_ATR * atr
    target = float(ma20)
    if stop >= entry:
        rule = f"The stop ({money(stop)}) would not be below the entry ({money(entry)}), so there is no valid plan."
        return _no_plan(symbol, "dip", rule, inputs, "dip")
    headline = f"Dip buy above {money(entry)}"
    rule = (
        f"Buy on a move above {money(entry)}, today's high ({money(day_high)}) × {DIP_ENTRY_FACTOR:g}, as confirmation "
        f"of the bounce. Stop at {money(stop)}, the {DIP_LOW_DAYS}-day low ({money(low_10d)}) less "
        f"{_day_ranges(DIP_STOP_ATR)} ({money(atr)}). Target the {DIP_MA_DAYS}-day average ({money(target)}), the "
        f"usual snap-back level. Sell at the close after {DIP_TIME_STOP_DAYS} trading days if neither the stop nor "
        "the target has hit."
    )
    reward_risk = (target - entry) / (entry - stop)
    if target <= entry:
        status, headline = "skip", POOR_REWARD
        line = f"Skip: no room up to the {DIP_MA_DAYS}-day ({money(target)})"
        rule += f" The {DIP_MA_DAYS}-day average is not above the entry, so there is no room to the target: skip."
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
