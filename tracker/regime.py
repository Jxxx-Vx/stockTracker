"""Regime sizing: the risk per trade scaled by the market mood and by the ticker's volatility, for the Rules account
and the regime-aware Traders personas. Claude's orders keep their own sizing.

- The mood (the adjusted one, after breadth) sets a factor: Risk-on 1.0×, Mixed 0.6×, Risk-off 0.4×
  (REGIME_RISK_FACTORS). An Unknown mood (no index data) leaves the risk as it is.
- Mixed and Risk-off also ask the Rules account's day and dip buys for a better reward:risk
  (REGIME_MIN_REWARD_RISK): 1.75 on Mixed days and 2.0 on Risk-off days, against the plans' own 1.5; dip
  (rebound) buys need 1.25, 1.5 and 1.75 (DIP_REGIME_MIN_REWARD_RISK).
- Volatility: ATR(14) as a fraction of the price, from the completed daily bars, labelled Low, Normal, High or
  Extreme (VOLATILITY_BANDS). High scales the risk by 0.7× and Extreme by 0.4×, on top of the mood's factor
  (VOLATILITY_RISK_FACTORS). A ticker without enough bars has no label and keeps its risk.

- Shorts turn the mood round (SHORT_REGIME_FACTORS): Risk-off 1.0×, Mixed 0.6×, Risk-on 0 (no shorts), and an
  Unknown mood 0 too; the volatility factor applies as it does to buys (short_risk_scale).

The portfolio heat cap belongs to the sizing, in tracker.accounts.
"""

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date

import pandas as pd

from tracker.config import (
    ATR_DAYS,
    DIP_MIN_REWARD_RISK,
    DIP_REGIME_MIN_REWARD_RISK,
    PLAN_MIN_REWARD_RISK,
    REGIME_MIN_REWARD_RISK,
    REGIME_RISK_FACTORS,
    SHORT_REGIME_FACTORS,
    VOLATILITY_BANDS,
    VOLATILITY_RISK_FACTORS,
)
from tracker.scoring import atr_pct

UNKNOWN = "Unknown"


@dataclass(frozen=True)
class RiskScale:
    """A buy's risk per trade after the mood and the volatility, with the decision-log line that says so."""

    base: float  # the risk fraction before scaling: 15%, 7.5% for a Rules dip, or a persona's own
    mood: str
    mood_factor: float
    volatility: dict | None  # {"atr_pct", "label", "factor"}, or None when unknown
    fraction: float  # base × mood_factor × the volatility factor
    line: str


def _pct(fraction: float) -> str:
    """0.09 → "9%", 0.063 → "6.3%", 0.0045 → "0.45%"."""
    return f"{round(fraction * 100, 2):g}%"


def mood_of(meta: Mapping) -> str:
    """The adjusted mood the snapshot holds: Risk-on, Mixed, Risk-off, or Unknown without one."""
    mood = (meta.get("mood") or {}).get("mood")
    return mood if isinstance(mood, str) and mood else UNKNOWN


def mood_factor(mood: str) -> float:
    """The mood's risk factor; 1.0 for an Unknown mood."""
    return REGIME_RISK_FACTORS.get(mood, 1.0)


def min_reward_risk(mood: str, style: str = "day") -> float:
    """The reward:risk a Rules day or dip buy needs on this mood; the plan's own minimum when it is Unknown. Dip
    (rebound) buys start from their plan's lower minimum (DIP_REGIME_MIN_REWARD_RISK)."""
    if style == "dip":
        return DIP_REGIME_MIN_REWARD_RISK.get(mood, DIP_MIN_REWARD_RISK)
    return REGIME_MIN_REWARD_RISK.get(mood, PLAN_MIN_REWARD_RISK)


# --- Volatility ---------------------------------------------------------------------------------------------------


def volatility_label(fraction) -> str | None:
    """The VOLATILITY_BANDS label of ATR as a fraction of the price; None when it isn't a finite number above 0."""
    if isinstance(fraction, bool) or not isinstance(fraction, int | float):
        return None
    if not math.isfinite(fraction) or fraction <= 0:
        return None
    return next(label for label, below in VOLATILITY_BANDS if fraction < below)


def volatility(fraction) -> dict | None:
    """{"atr_pct", "label", "factor"} for ATR as a fraction of the price; None when it can't be labelled."""
    label = volatility_label(fraction)
    if label is None:
        return None
    return {"atr_pct": float(fraction), "label": label, "factor": VOLATILITY_RISK_FACTORS[label]}


def volatility_of(daily: pd.DataFrame | None, before: date) -> dict | None:
    """A ticker's volatility from its daily bars dated before `before` (the session being traded): ATR(14) over the
    last of those closes. None with fewer than ATR_DAYS + 1 such bars, or a range that isn't a number."""
    if daily is None or len(daily) == 0:
        return None
    if int((daily.index.date < before).sum()) < ATR_DAYS + 1:
        return None
    try:
        return volatility(atr_pct(daily, before))
    except (KeyError, IndexError, ValueError, ZeroDivisionError):
        return None


def volatility_map(daily: Mapping[str, pd.DataFrame], symbols: Iterable[str], before: date) -> dict[str, dict]:
    """Each symbol's volatility (the snapshot's meta["volatility"]); one without enough bars is left out."""
    out = {}
    for symbol in symbols:
        found = volatility_of(daily.get(symbol), before)
        if found is not None:
            out[symbol] = found
    return out


def volatility_words(vol: dict | None) -> str:
    """ "volatility High (ATR 4.2% of the price)" or "volatility unknown"."""
    if not vol:
        return "volatility unknown"
    return f"volatility {vol['label']} (ATR {vol['atr_pct']:.1%} of the price)"


# --- The risk per trade -------------------------------------------------------------------------------------------


def risk_scale(meta: Mapping, symbol: str, base: float) -> RiskScale:
    """`base` scaled by the snapshot's mood and the symbol's volatility (meta["volatility"]), with its log line,
    e.g. "Mixed market: risk 0.6× · volatility High (ATR 4.2% of the price): risk 0.7× → 15% × 0.42 = 6.3% risk
    per trade"."""
    mood = mood_of(meta)
    by_mood = mood_factor(mood)
    vol = (meta.get("volatility") or {}).get(symbol)
    vol = vol if isinstance(vol, dict) and vol.get("label") in VOLATILITY_RISK_FACTORS else None
    by_vol = VOLATILITY_RISK_FACTORS[vol["label"]] if vol else 1.0
    factor = round(by_mood * by_vol, 4)
    fraction = round(base * factor, 6)
    head = f"Market mood unknown: risk {by_mood:.1f}×" if mood == UNKNOWN else f"{mood} market: risk {by_mood:.1f}×"
    result = f"{_pct(fraction)} risk per trade" if factor == 1 else f"{_pct(base)} × {factor:g} = {_pct(fraction)} risk per trade"
    line = f"{head} · {volatility_words(vol)}: risk {by_vol:.1f}× → {result}"
    return RiskScale(base, mood, by_mood, vol, fraction, line)


def short_risk_scale(meta: Mapping, symbol: str, base: float) -> RiskScale:
    """A short's risk per trade: `base` × the mood's short factor (SHORT_REGIME_FACTORS: Risk-off 1.0×, Mixed 0.6×,
    Risk-on 0, Unknown 0) × the volatility factor, with its log line. A fraction of 0 means no short today."""
    mood = mood_of(meta)
    by_mood = SHORT_REGIME_FACTORS.get(mood, 0.0)
    vol = (meta.get("volatility") or {}).get(symbol)
    vol = vol if isinstance(vol, dict) and vol.get("label") in VOLATILITY_RISK_FACTORS else None
    by_vol = VOLATILITY_RISK_FACTORS[vol["label"]] if vol else 1.0
    factor = round(by_mood * by_vol, 4)
    fraction = round(base * factor, 6)
    head = f"{mood} market: shorts {by_mood:.1f}×" if mood != UNKNOWN else "Market mood unknown: no shorts"
    line = f"{head} · {volatility_words(vol)}: risk {by_vol:.1f}× → {_pct(base)} × {factor:g} = {_pct(fraction)} risk per short"
    return RiskScale(base, mood, by_mood, vol, fraction, line)
