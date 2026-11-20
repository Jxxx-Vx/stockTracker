from dataclasses import asdict

import pytest

from tests.series import daily_frame
from tracker.breadth import market_breadth
from tracker.config import BREADTH_SECTORS
from tracker.mood import (
    IndexState,
    adjust_mood,
    benchmark_avg_return,
    classify_mood,
    index_state,
    market_mood,
    mood_line,
)

up, mid, low = IndexState(110, 100, 90), IndexState(95, 100, 90), IndexState(80, 100, 90)


def rising(bars=300):
    return [100 * 1.001**i for i in range(bars)]


def test_index_state_reads_the_averages():
    state = index_state(daily_frame(rising()))
    closes = rising()
    assert state.price == pytest.approx(closes[-1])
    assert state.ma50 == pytest.approx(sum(closes[-50:]) / 50)
    assert state.ma200 == pytest.approx(sum(closes[-200:]) / 200)
    assert state.above_50 and state.above_200
    assert not mid.above_50 and mid.above_200


def test_index_state_needs_200_closes():
    assert index_state(daily_frame(rising(199))) is None
    assert index_state(None) is None


def test_risk_on_needs_both_above_both_and_a_calm_vix():
    assert classify_mood(up, up, 19.9) == "Risk-on"
    assert classify_mood(up, up, 20.0) == "Mixed"
    assert classify_mood(up, mid, 15) == "Mixed"


def test_risk_off_when_both_below_the_50_day_or_vix_high():
    assert classify_mood(mid, low, 15) == "Risk-off"
    assert classify_mood(up, up, 25.0) == "Risk-off"
    assert classify_mood(up, up, 24.9) == "Mixed"


def test_mood_line():
    assert (
        mood_line("Risk-off", mid, low, 24.1, 1.3)
        == "Market: Risk-off · S&P below 50-day, above 200-day · Nasdaq below 50- & 200-day · VIX 24.1 ▲"
    )


def test_mood_line_index_wording_and_arrows():
    above_50_below_200 = IndexState(95, 90, 100)
    line = mood_line("Mixed", up, above_50_below_200, 18.0, -0.4)
    assert line == "Market: Mixed · S&P above 50- & 200-day · Nasdaq above 50-day, below 200-day · VIX 18.0 ▼"


def test_market_mood_from_frames():
    daily = {"SPY": daily_frame(rising()), "QQQ": daily_frame(rising()), "^VIX": daily_frame([15.0] * 300)}
    mood = market_mood(daily)
    assert mood.mood == "Risk-on"
    assert mood.vix == 15.0 and mood.vix_change == 0
    assert mood.line == "Market: Risk-on · S&P above 50- & 200-day · Nasdaq above 50- & 200-day · VIX 15.0"
    assert mood.spy == asdict(index_state(daily["SPY"])) and mood.qqq == asdict(index_state(daily["QQQ"]))


def test_market_mood_vix_change_uses_the_previous_close():
    vix = daily_frame([15.0] * 298 + [22.8, 24.1])
    mood = market_mood({"SPY": daily_frame(rising()), "QQQ": daily_frame(rising()), "^VIX": vix})
    assert mood.vix == 24.1 and mood.vix_change == pytest.approx(1.3)
    assert mood.mood == "Mixed" and mood.line.endswith("VIX 24.1 ▲")


def test_mood_unknown_when_a_benchmark_is_missing():
    full = {"SPY": daily_frame(rising()), "QQQ": daily_frame(rising()), "^VIX": daily_frame([15.0] * 300)}
    for daily in ({"SPY": full["SPY"], "QQQ": full["QQQ"]}, full | {"QQQ": daily_frame(rising(150))},
                  full | {"^VIX": daily_frame([15.0])}, {}):
        mood = market_mood(daily)
        assert (mood.mood, mood.line, mood.base_mood, mood.adjusted_by) == ("Unknown", "Market: no data", None, None)
        assert mood.breadth == market_breadth(daily)  # still reported, every missing part as n/a


def test_benchmark_avg_return():
    expected = ((1.001**63 - 1) + (1.001**126 - 1)) / 2
    assert benchmark_avg_return(daily_frame(rising())) == pytest.approx(expected)
    assert benchmark_avg_return(daily_frame(rising(100))) is None
    assert benchmark_avg_return(None) is None


# --- Breadth adjusts the mood -------------------------------------------------------------------------------------


WEAK = {"label": "Weak", "vix_trend": {"direction": "rising"}}
HEALTHY_VIX_FALLING = {"label": "Healthy", "vix_trend": {"direction": "falling"}}
HEALTHY_VIX_RISING = {"label": "Healthy", "vix_trend": {"direction": "rising"}}


def test_adjust_mood_rules():
    assert adjust_mood("Risk-on", WEAK) == ("Mixed", "narrow rally")
    assert adjust_mood("Risk-on", HEALTHY_VIX_FALLING) == ("Risk-on", None)
    assert adjust_mood("Risk-on", {"label": "Mixed"}) == ("Risk-on", None)
    assert adjust_mood("Risk-off", HEALTHY_VIX_FALLING) == ("Mixed", "improving breadth")
    assert adjust_mood("Risk-off", HEALTHY_VIX_RISING) == ("Risk-off", None)
    assert adjust_mood("Risk-off", WEAK) == ("Risk-off", None)
    assert adjust_mood("Mixed", WEAK) == ("Mixed", None) and adjust_mood("Mixed", HEALTHY_VIX_FALLING) == ("Mixed", None)
    assert adjust_mood("Risk-on", {"label": "Unknown"}) == ("Risk-on", None)


def with_breadth(spy: list[float], vix: list[float], peers: float, sectors_rising: int, term=(15.0, 18.0)) -> dict:
    """SPY and QQQ on `spy`; RSP and IWM on `spy` with the last close times `peers`; sectors rising or falling."""
    frames = {"SPY": daily_frame(spy), "QQQ": daily_frame(spy), "^VIX": daily_frame(vix)}
    frames["RSP"] = frames["IWM"] = daily_frame(spy[:-1] + [spy[-1] * peers])
    for i, symbol in enumerate(BREADTH_SECTORS):
        frames[symbol] = daily_frame([100 * (1.001 if i < sectors_rising else 0.999) ** n for n in range(300)])
    frames["^VIX9D"], frames["^VIX3M"] = daily_frame([term[0]]), daily_frame([term[1]])
    return frames


def test_risk_on_with_weak_breadth_is_a_narrow_rally():
    mood = market_mood(with_breadth(rising(), [15.0] * 299 + [16.0], 0.95, 2, term=(19.0, 18.0)))
    assert mood.breadth["label"] == "Weak"
    assert (mood.base_mood, mood.mood, mood.adjusted_by) == ("Risk-on", "Mixed", "narrow rally")
    assert mood.line == (
        "Market: Mixed (narrow rally) · S&P above 50- & 200-day · Nasdaq above 50- & 200-day · VIX 16.0 ▲"
    )


def test_risk_off_with_healthy_breadth_and_vix_falling_is_improving():
    falling = [100 * 0.999**i for i in range(300)]
    mood = market_mood(with_breadth(falling, [20.0] * 299 + [18.0], 1.0, 11))
    assert mood.breadth["label"] == "Healthy" and mood.breadth["vix_trend"]["direction"] == "falling"
    assert (mood.base_mood, mood.mood, mood.adjusted_by) == ("Risk-off", "Mixed", "improving breadth")
    assert mood.line.startswith("Market: Mixed (improving breadth) · S&P below 50- & 200-day")


def test_risk_off_stays_when_vix_is_rising():
    falling = [100 * 0.999**i for i in range(300)]
    mood = market_mood(with_breadth(falling, [18.0] * 299 + [20.0], 1.0, 11))
    assert mood.breadth["label"] == "Healthy" and mood.breadth["vix_trend"]["direction"] == "rising"
    assert (mood.mood, mood.adjusted_by) == ("Risk-off", None)
    assert mood.line.startswith("Market: Risk-off · ")
