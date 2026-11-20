"""Market mood (addendum A8) from SPY, QQQ and ^VIX, and the Nasdaq's average return for strength (A7)."""

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Literal

import pandas as pd

from tracker.config import MOOD_VIX_CALM_BELOW, MOOD_VIX_FEAR_FROM, RET_3M_DAYS, RET_6M_DAYS

NO_DATA_LINE = "Market: no data"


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


def _index_words(state: IndexState) -> str:
    if state.above_50 == state.above_200:
        return f"{'above' if state.above_50 else 'below'} 50- & 200-day"
    if state.above_200:
        return "below 50-day, above 200-day"
    return "above 50-day, below 200-day"


def mood_line(mood: str, spy: IndexState, qqq: IndexState, vix: float, vix_change: float) -> str:
    """The header line, e.g. "Market: Risk-off · S&P below 50-day, above 200-day · Nasdaq … · VIX 24.1 ▲"."""
    arrow = " ▲" if vix_change > 0 else " ▼" if vix_change < 0 else ""
    return f"Market: {mood} · S&P {_index_words(spy)} · Nasdaq {_index_words(qqq)} · VIX {vix:.1f}{arrow}"


def market_mood(daily: Mapping[str, pd.DataFrame]) -> Mood:
    """The mood from the "SPY", "QQQ" and "^VIX" daily frames; Unknown when any is missing or too short."""
    spy, qqq = index_state(daily.get("SPY")), index_state(daily.get("QQQ"))
    vix_closes = _closes(daily.get("^VIX"), "close")
    if spy is None or qqq is None or len(vix_closes) < 2:
        return Mood("Unknown", NO_DATA_LINE)
    vix = float(vix_closes.iloc[-1])
    vix_change = vix - float(vix_closes.iloc[-2])
    mood = classify_mood(spy, qqq, vix)
    return Mood(mood, mood_line(mood, spy, qqq, vix, vix_change), asdict(spy), asdict(qqq), vix, vix_change)


def benchmark_avg_return(daily: pd.DataFrame | None) -> float | None:
    """The mean of the 63- and 126-day adj_close returns, as for a ranked name; None when the history is too short."""
    closes = _closes(daily, "adj_close")
    if len(closes) <= RET_6M_DAYS:
        return None
    price = float(closes.iloc[-1])
    ret_3m, ret_6m = (price / float(closes.iloc[-1 - days]) - 1 for days in (RET_3M_DAYS, RET_6M_DAYS))
    return (ret_3m + ret_6m) / 2
