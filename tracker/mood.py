"""Market mood (addendum A8) from SPY, QQQ and ^VIX, adjusted by market breadth, and the Nasdaq's average return
for strength (A7).

The base rule (classify_mood) is unchanged; breadth (tracker/breadth.py) then moves it toward Mixed in two cases
(adjust_mood): a Risk-on market on Weak breadth is a "narrow rally", and a Risk-off market on Healthy breadth with
VIX falling shows "improving breadth". `mood` is the adjusted mood, the one the Rules account acts on.
"""

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Literal

import pandas as pd

from tracker.breadth import market_breadth
from tracker.config import MOOD_VIX_CALM_BELOW, MOOD_VIX_FEAR_FROM, RET_3M_DAYS, RET_6M_DAYS

NO_DATA_LINE = "Market: no data"
NARROW_RALLY = "narrow rally"
IMPROVING_BREADTH = "improving breadth"


@dataclass
class IndexState:
    price: float
    ma50: float
    ma200: float

    @property
    def above_50(self) -> bool:
        return self.price > self.ma50

    @property
    def above_200(self) -> bool:
        return self.price > self.ma200


@dataclass
class Mood:
    mood: Literal["Risk-on", "Mixed", "Risk-off", "Unknown"]
    line: str
    spy: dict | None = None  # asdict(IndexState)
    qqq: dict | None = None
    vix: float | None = None
    vix_change: float | None = None
    base_mood: str | None = None  # classify_mood's answer before breadth adjusted it
    adjusted_by: str | None = None  # NARROW_RALLY, IMPROVING_BREADTH or None
    breadth: dict | None = None  # breadth.market_breadth: every metric, its points, the label and reason lines


def _closes(daily: pd.DataFrame | None, column: str) -> pd.Series:
    return pd.Series(dtype=float) if daily is None else daily[column].dropna()


def index_state(daily: pd.DataFrame | None) -> IndexState | None:
    """The last adj_close against its 50- and 200-day averages; None with fewer than 200 closes."""
    closes = _closes(daily, "adj_close")
    if len(closes) < 200:
        return None
    return IndexState(float(closes.iloc[-1]), float(closes.iloc[-50:].mean()), float(closes.iloc[-200:].mean()))


def classify_mood(spy: IndexState, qqq: IndexState, vix: float) -> str:
    """Risk-on when both indexes are above both averages and the VIX is calm; Risk-off when both are below
    their 50-day or the VIX is high; Mixed otherwise."""
    if (not spy.above_50 and not qqq.above_50) or vix >= MOOD_VIX_FEAR_FROM:
        return "Risk-off"
    if spy.above_50 and spy.above_200 and qqq.above_50 and qqq.above_200 and vix < MOOD_VIX_CALM_BELOW:
        return "Risk-on"
    return "Mixed"


def adjust_mood(mood: str, breadth: dict) -> tuple[str, str | None]:
    """(mood, reason): Risk-on on Weak breadth becomes Mixed ("narrow rally"); Risk-off on Healthy breadth with
    VIX falling becomes Mixed ("improving breadth"); otherwise the mood stands and the reason is None."""
    label = breadth.get("label")
    if mood == "Risk-on" and label == "Weak":
        return "Mixed", NARROW_RALLY
    if mood == "Risk-off" and label == "Healthy" and (breadth.get("vix_trend") or {}).get("direction") == "falling":
        return "Mixed", IMPROVING_BREADTH
    return mood, None


def _index_words(state: IndexState) -> str:
    if state.above_50 == state.above_200:
        return f"{'above' if state.above_50 else 'below'} 50- & 200-day"
    if state.above_200:
        return "below 50-day, above 200-day"
    return "above 50-day, below 200-day"


def mood_line(
    mood: str, spy: IndexState, qqq: IndexState, vix: float, vix_change: float, adjusted_by: str | None = None
) -> str:
    """The header line, e.g. "Market: Risk-off · S&P below 50-day, above 200-day · Nasdaq … · VIX 24.1 ▲"; an
    adjusted mood names its reason, "Market: Mixed (narrow rally) · …"."""
    arrow = " ▲" if vix_change > 0 else " ▼" if vix_change < 0 else ""
    word = f"{mood} ({adjusted_by})" if adjusted_by else mood
    return f"Market: {word} · S&P {_index_words(spy)} · Nasdaq {_index_words(qqq)} · VIX {vix:.1f}{arrow}"


def market_mood(daily: Mapping[str, pd.DataFrame]) -> Mood:
    """The mood from the "SPY", "QQQ" and "^VIX" daily frames, adjusted by the breadth the frames show; Unknown
    when any of the three is missing or too short (breadth is still reported then, unadjusted)."""
    breadth = market_breadth(daily)
    spy, qqq = index_state(daily.get("SPY")), index_state(daily.get("QQQ"))
    vix_closes = _closes(daily.get("^VIX"), "close")
    if spy is None or qqq is None or len(vix_closes) < 2:
        return Mood("Unknown", NO_DATA_LINE, breadth=breadth)
    vix = float(vix_closes.iloc[-1])
    vix_change = vix - float(vix_closes.iloc[-2])
    base = classify_mood(spy, qqq, vix)
    mood, adjusted_by = adjust_mood(base, breadth)
    line = mood_line(mood, spy, qqq, vix, vix_change, adjusted_by)
    return Mood(mood, line, asdict(spy), asdict(qqq), vix, vix_change, base, adjusted_by, breadth)


def benchmark_avg_return(daily: pd.DataFrame | None) -> float | None:
    """The mean of the 63- and 126-day adj_close returns, as for a ranked name; None when the history is too short."""
    closes = _closes(daily, "adj_close")
    if len(closes) <= RET_6M_DAYS:
        return None
    price = float(closes.iloc[-1])
    ret_3m, ret_6m = (price / float(closes.iloc[-1 - days]) - 1 for days in (RET_3M_DAYS, RET_6M_DAYS))
    return (ret_3m + ret_6m) / 2
